import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type Dialog, type Page } from '@playwright/test'

// Screenshots go to E2E_SCREENSHOT_DIR when set (kept out of the repository), else test-results/.
const SHOTS = process.env.E2E_SCREENSHOT_DIR ?? 'test-results'
const REPO_ROOT = resolve(fileURLToPath(new URL('.', import.meta.url)), '..', '..')

async function audioMetadata(page: Page) {
  const audio = page.getByTestId('audio')
  await expect(audio).toHaveAttribute('src', /\/jobs\/[0-9a-f]{32}\/files\/(piece|mix)\.wav$/)
  // the element itself must load the WAV from the backend (not just have a src)
  await page.waitForFunction(() => {
    const el = document.querySelector<HTMLAudioElement>('[data-testid="audio"]')
    return !!el && el.readyState >= 1 && el.duration > 0 && !el.error
  }, null, { timeout: 30_000 })
  return audio.evaluate((el: HTMLAudioElement) => ({ src: el.src, duration: el.duration, readyState: el.readyState }))
}

/** Collects Content-Security-Policy violations reported by the page. */
function cspViolations(page: Page): string[] {
  const seen: string[] = []
  page.on('console', (m) => {
    if (/Content Security Policy/i.test(m.text())) seen.push(m.text())
  })
  return seen
}

test('compose → listen → edit → re-render', async ({ page, request }) => {
  const violations = cspViolations(page)
  const nav = await page.goto('/')
  const csp = nav?.headers()['content-security-policy'] ?? ''
  expect(csp).toContain(`default-src 'self'`)
  expect(csp).toMatch(/connect-src 'self' http:\/\/127\.0\.0\.1:\d+/)
  expect(csp).not.toContain('unsafe-inline')
  await expect(page.getByTestId('backend-status')).toContainText('API')

  // ---- compose (offline rule-based provider: no LLM)
  await page.getByLabel('Instruction').fill('a slow waltz for bell')
  await expect(page.getByLabel('Provider')).toHaveValue('rule-based')
  await page.getByLabel('Max iterations').fill('1')
  await page.getByLabel('Sample rate (Hz)').selectOption('22050')
  await page.getByTestId('compose-button').click()

  const jobStatus = page.getByTestId('job-status')
  await expect(jobStatus).toContainText('compose', { timeout: 10_000 })
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })
  await expect(page.getByTestId('job-error')).toHaveCount(0)

  const editor = page.getByTestId('editor')
  await expect(editor).toHaveValue(/meter 3\/4/)
  await expect(editor).toHaveValue(/tempo 132/)

  // ---- listen
  const first = await audioMetadata(page)
  expect(first.duration).toBeGreaterThan(1)
  const wav = await request.get(first.src)
  expect(wav.status()).toBe(200)
  expect((await wav.body()).subarray(0, 4).toString('latin1')).toBe('RIFF')

  // timeline from the job's Music IR, spectrogram from POST /analyze
  await expect(page.getByTestId('timeline')).toBeVisible()
  await expect(page.getByTestId('timeline-counts')).toContainText(/[1-9]\d* notes/)
  await expect(page.getByTestId('spectrogram')).toBeVisible()
  expect(await page.getByTestId('spectrogram').evaluate((c: HTMLCanvasElement) => c.width * c.height)).toBeGreaterThan(0)
  await page.screenshot({ path: `${SHOTS}/01-composed.png`, fullPage: true })

  // ---- edit: a syntax error is reported by /check with line:col and blocks rendering
  const composed = await editor.inputValue()
  await editor.fill(composed.replace('tempo 132', 'tempo 132 :'))
  const diagnostics = page.getByTestId('diagnostics')
  await expect(diagnostics).toContainText(/\d+:\d+/)
  await expect(diagnostics).toContainText('error')
  await expect(page.getByTestId('render-button')).toBeDisabled()
  await page.screenshot({ path: `${SHOTS}/02-diagnostics.png`, fullPage: true })

  // fix it with a real musical change
  await editor.fill(composed.replace('tempo 132', 'tempo 90'))
  await expect(page.getByTestId('check-status')).toContainText('no errors')
  await expect(diagnostics).toHaveCount(0)

  // ---- re-render
  // the render rate follows the piece being heard
  await expect(page.getByLabel('Render rate (Hz)')).toHaveValue('22050')
  await page.getByTestId('render-button').click()
  await expect(jobStatus).toContainText('render', { timeout: 10_000 })
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })

  const second = await audioMetadata(page)
  expect(second.src).not.toBe(first.src)
  expect(second.src).toMatch(/\/mix\.wav$/)
  // the render job used the edited source
  const src = await request.get(second.src.replace(/mix\.wav$/, 'piece.msc'))
  expect(await src.text()).toContain('tempo 90')
  await expect(editor).toHaveValue(/tempo 90/)
  await expect(page.getByTestId('timeline-counts')).toContainText(/[1-9]\d* notes/)

  // history lists both jobs of this test (other specs may have created jobs before it)
  const jobId = (url: string) => /\/jobs\/([0-9a-f]{32})\//.exec(url)![1]!.slice(0, 8)
  const openCompose = page.getByRole('button', { name: new RegExp(`^Open compose job ${jobId(first.src)},`) })
  const openRender = page.getByRole('button', { name: new RegExp(`^Open render job ${jobId(second.src)},`) })
  const anyRender = page.getByRole('button', { name: /^Open render job/ })
  await expect(openRender).toHaveCount(1)
  await expect(openCompose).toHaveCount(1)
  await page.screenshot({ path: `${SHOTS}/03-rerendered.png`, fullPage: true })

  // ---- #81: Ctrl/⌘+Enter inside the /check debounce must not submit broken source
  await editor.fill(composed.replace('tempo 132', 'tempo 90 :'))
  await editor.press('Control+Enter')
  await expect(diagnostics).toContainText('error')
  await expect(page.getByText('fix the errors in the editor before rendering')).toBeVisible()
  await expect(page.getByTestId('check-announcement')).toHaveText(/^\d+ errors?$/)
  await page.getByRole('button', { name: 'Refresh' }).click()
  // no new render job: the newest one is still the render above
  await expect(anyRender.first()).toHaveAccessibleName(new RegExp(`^Open render job ${jobId(second.src)},`))

  // ---- #81: opening a history item asks before discarding unsaved edits
  // the confirmation comes after the job is fetched: wait for each dialog explicitly
  let dialog = page.waitForEvent('dialog')
  await openCompose.click()
  await (await dialog).dismiss()
  await expect(page.getByTestId('check-announcement')).toHaveText(/^\d+ errors?$/)
  await expect(editor).toHaveValue(/tempo 90 :/)
  dialog = page.waitForEvent('dialog')
  await openCompose.click()
  await (await dialog).accept()
  await expect(editor).toHaveValue(/tempo 132/)
  await expect(page.getByTestId('check-status')).toContainText('no errors')
  // the source came from a job: opening the render job now needs no confirmation
  const unexpected: string[] = []
  const onDialog = (d: Dialog) => {
    unexpected.push(d.message())
    void d.dismiss()
  }
  page.on('dialog', onDialog)
  await openRender.click()
  await expect(editor).toHaveValue(/tempo 90\n/)
  page.off('dialog', onDialog)
  expect(unexpected).toEqual([])

  expect(violations).toEqual([])
})

test('#134: a failed /check is retried when rendering, once the backend answers again', async ({ page, request }) => {
  const violations = cspViolations(page)
  await page.goto('/')
  await expect(page.getByTestId('backend-status')).toContainText('API')
  await expect(page.getByTestId('check-status')).toContainText('no errors')

  // the next POST /check fails at the network level; every later one reaches the backend
  let failed = 0
  await page.route('**/check', (route) => {
    if (route.request().method() === 'POST' && failed === 0) {
      failed++
      return route.abort('connectionrefused')
    }
    return route.continue()
  })
  const editor = page.getByTestId('editor')
  const source = (await editor.inputValue()).replace(/tempo \d+/, 'tempo 77')
  await editor.fill(source)
  await expect(page.getByTestId('check-announcement')).toHaveText(/^Check failed/)
  expect(failed).toBe(1)

  await page.getByLabel('Render rate (Hz)').selectOption('22050')
  await page.getByTestId('render-button').click()
  await expect(page.getByTestId('job-status')).toContainText('render', { timeout: 10_000 })
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })
  await expect(page.getByTestId('check-announcement')).toHaveText('No errors')
  // this test's own job rendered exactly the edited text
  const { src } = await audioMetadata(page)
  const msc = await request.get(src.replace(/mix\.wav$/, 'piece.msc'))
  expect(await msc.text()).toBe(source)
  expect(violations).toEqual([])
})

test('timeline shows notes, synth gestures and control curves of a hand-written piece', async ({ page }) => {
  const source = readFileSync(new URL('../../examples/param_control.msc', import.meta.url), 'utf-8')
  await page.goto('/')
  await expect(page.getByTestId('backend-status')).toContainText('API')
  await page.getByTestId('editor').fill(source)
  await expect(page.getByTestId('check-status')).toContainText('no errors')
  await page.getByLabel('Render rate (Hz)').selectOption('22050')
  await page.getByTestId('render-button').click()
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })
  await audioMetadata(page)
  // param_control.msc: 4 bass notes + 12 x 2 bell notes, 1 granular tone, 4 track + 3 bus curves
  await expect(page.getByTestId('timeline-counts')).toContainText('28 notes · 1 synth · 0 audio · 7 control curves')
  const timeline = page.getByTestId('timeline')
  await expect(timeline).toContainText('line · cutoff')
  await expect(timeline).toContainText('bus space · space.1.cutoff')
  await expect(timeline.locator('path.curve')).toHaveCount(7)
  await expect(page.getByTestId('spectrogram')).toBeVisible()

  // clicking an event reveals its source line in the editor
  await page.getByText(/^Event list/).click()
  await page.getByRole('button', { name: /^line: note A1 @ 0\.000 s/ }).click()
  const sel = await page.getByTestId('editor').evaluate((el: HTMLTextAreaElement) =>
    el.value.slice(el.selectionStart, el.selectionEnd))
  expect(sel).toContain('seq [A1:4s, A1:4s, F1:4s, E1:4s]')
  await page.screenshot({ path: `${SHOTS}/04-param-control.png`, fullPage: true })
})

test('#149: the job panel shows the warnings the renderer reported for this test\'s job', async ({ page, request }) => {
  const violations = cspViolations(page)
  await page.goto('/')
  await expect(page.getByTestId('backend-status')).toContainText('API')
  // a sine at 20 kHz lies above the Nyquist frequency at 22.05 kHz: the renderer leaves it out
  // and reports a warning (#137). Only the warnings' presence is asserted, not their wording.
  const source = 'piece "nyquist" { instrument s = synth.sine() part p on s { at 0s: seq [20000hz:0.5s] } }\n'
  await page.getByTestId('editor').fill(source)
  await expect(page.getByTestId('check-status')).toContainText('no errors')
  await page.getByLabel('Render rate (Hz)').selectOption('22050')
  await page.getByTestId('render-button').click()
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })

  // the panel lists exactly what the API reports for this test's own job
  const { src } = await audioMetadata(page)
  const res = await request.get(src.replace(/\/files\/mix\.wav$/, ''))
  expect(res.status()).toBe(200)
  const reported: unknown[] = (await res.json()).result.render.warnings
  expect(reported.length).toBeGreaterThan(0)
  const items = page.getByTestId('render-warnings').locator('li')
  await expect(items).toHaveCount(reported.length)
  await expect(items.first()).toHaveText(String(reported[0]))
  expect(violations).toEqual([])
})

test('#170: a superseded /analyze of the shown job is retried, not reported', async ({ page }) => {
  const violations = cspViolations(page)
  // The first /analyze answers 409 "superseded" (as when the Analysis view asks for another job
  // while this one runs); the retry reaches the real backend.
  let superseded = 0
  await page.route('**/analyze', async (route) => {
    if (route.request().method() !== 'POST' || superseded > 0) return route.fallback()
    superseded++
    const origin = await route.request().headerValue('origin')
    return route.fulfill({
      status: 409,
      contentType: 'application/json',
      headers: origin ? { 'access-control-allow-origin': origin } : {},
      body: JSON.stringify({ detail: 'superseded by a newer analysis request for another job' }),
    })
  })
  await page.goto('/')
  await expect(page.getByTestId('backend-status')).toContainText('API')
  await expect(page.getByTestId('check-status')).toContainText('no errors')
  await page.getByLabel('Render rate (Hz)').selectOption('22050')
  await page.getByTestId('render-button').click()
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })
  await expect(page.getByTestId('spectrogram')).toBeVisible()
  expect(superseded).toBe(1)
  await expect(page.getByText(/superseded/)).toHaveCount(0)
  expect(violations).toEqual([])
})

test('#181: Retry by keyboard after a failed /analyze keeps focus on the heading and shows the spectrogram', async ({ page }) => {
  const violations = cspViolations(page)
  // the first /analyze fails with 500; the retry reaches the real backend
  let failed = 0
  await page.route('**/analyze', async (route) => {
    if (route.request().method() !== 'POST' || failed > 0) return route.fallback()
    failed++
    const origin = await route.request().headerValue('origin')
    return route.fulfill({
      status: 500,
      contentType: 'application/json',
      headers: origin ? { 'access-control-allow-origin': origin } : {},
      body: JSON.stringify({ detail: 'analysis exploded' }),
    })
  })
  await page.goto('/')
  await expect(page.getByTestId('backend-status')).toContainText('API')
  await expect(page.getByTestId('check-status')).toContainText('no errors')
  await page.getByLabel('Render rate (Hz)').selectOption('22050')
  await page.getByTestId('render-button').click()
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })

  await expect(page.getByTestId('spectrogram-error')).toContainText('analysis exploded')
  expect(failed).toBe(1)
  const retry = page.getByTestId('spectrogram-retry')
  await retry.focus()
  await expect(retry).toBeFocused()
  await page.keyboard.press('Enter')

  await expect(page.getByTestId('spectrogram')).toBeVisible()
  await expect(page.locator('#spectrogram-heading')).toBeFocused()
  await expect(retry).toHaveCount(0)
  await expect(page.getByTestId('spectrogram-status')).toHaveText('')
  await expect(page.locator('[aria-busy="true"]')).toHaveCount(0)
  expect(violations).toEqual([])
})

test('#196: compose with a dossier shows its provenance and an honest anti-copy status', async ({ page, request }) => {
  const violations = cspViolations(page)
  // a dossier in this run's own temporary store, made with the real `musica ref new`; its
  // request text is markup on purpose: the Studio must show it as text
  const home = process.env.E2E_HOME
  expect(home).toBeTruthy()
  const xss = '<img src=x onerror="window.__pwned=1">'
  const out = execFileSync('uv', ['run', 'musica', 'ref', 'new', '--composer', xss, '--form', 'chorale'], {
    cwd: REPO_ROOT,
    env: { ...process.env, MUSICASCRIPT_HOME: home },
    encoding: 'utf-8',
  })
  const id: string = JSON.parse(out).id
  expect(id).toMatch(/^dos-[0-9a-f]{16}$/)

  await page.goto('/')
  await expect(page.getByTestId('backend-status')).toContainText('API')
  const field = page.getByLabel('Reference dossier (optional)')
  await expect(page.locator(`#compose-dossier-options option[value="${id}"]`)).toHaveCount(1)
  await field.fill('dos-not-an-id')
  await expect(field).toHaveAttribute('aria-invalid', 'true')
  await page.getByLabel('Instruction').fill('a slow waltz for bell')
  await expect(page.getByTestId('compose-button')).toBeDisabled()
  await field.fill(id)
  await expect(field).toHaveAttribute('aria-invalid', 'false')
  await expect(page.getByTestId('compose-dossier-hint')).toContainText(xss)

  await page.getByLabel('Max iterations').fill('1')
  await page.getByLabel('Sample rate (Hz)').selectOption('22050')
  await page.getByTestId('compose-button').click()
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })

  // the panel says what the API recorded for this job: the rule-based composer cites nothing
  // and the dossier has no note data, so the check is "not checked", never a pass
  const panel = page.getByTestId('dossier-result')
  await expect(panel).toContainText(id)
  const { src } = await audioMetadata(page)
  const job = await (await request.get(src.replace(/\/files\/piece\.wav$/, ''))).json()
  expect(job.result.dossier.dossier_id).toBe(id)
  expect(job.result.anti_copy.status).toBe('not_checked')
  const status = page.getByTestId('anti-copy-status')
  await expect(status).toHaveAttribute('data-status', 'not_checked')
  await expect(status).toHaveAttribute('data-tone', 'incomplete')
  await expect(status).toContainText('not a pass')
  await expect(panel).toContainText('The composer cited no dossier items.')
  const warnings = page.getByTestId('dossier-warnings').locator('li')
  await expect(warnings).toHaveCount(job.result.warnings.length)
  await expect(warnings.first()).toHaveText(job.result.warnings[0])

  expect(await page.evaluate(() => (window as unknown as { __pwned?: number }).__pwned)).toBeUndefined()
  await expect(page.locator('img')).toHaveCount(0)
  await page.screenshot({ path: `${SHOTS}/196-dossier.png`, fullPage: true })
  expect(violations).toEqual([])
})
