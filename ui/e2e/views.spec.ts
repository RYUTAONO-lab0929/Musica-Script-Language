import { expect, test, type Page } from '@playwright/test'

// One test per screen added in #30, against the real backend started by global-setup.ts.
// The tests do not depend on which spec ran first; within this file they run in order (the
// history test opens the render the analysis test made). Screenshots: E2E_SCREENSHOT_DIR.
const SHOTS = process.env.E2E_SCREENSHOT_DIR ?? 'test-results'
const HOME = process.env.E2E_HOME ?? ''

test.describe.configure({ mode: 'serial' })

/** Collects Content-Security-Policy violations reported by the page. */
function cspViolations(page: Page): string[] {
  const seen: string[] = []
  page.on('console', (m) => {
    if (/Content Security Policy/i.test(m.text())) seen.push(m.text())
  })
  return seen
}

async function open(page: Page, hash: string) {
  await page.goto(`/${hash}`)
  await expect(page.getByTestId('backend-status')).toContainText('API')
}

/** No local path of the test home (and so of the asset root) may appear on the page. */
async function expectNoLocalPaths(page: Page) {
  expect(HOME).not.toBe('')
  const text = await page.locator('body').innerText()
  expect(text).not.toContain(HOME)
  expect(text).not.toContain('e2e-samples')
}

test('composer library shows claims, sources with licence and access date, and measured evidence', async ({ page }) => {
  const violations = cspViolations(page)
  await open(page, '')
  // keyboard navigation: the screen links are ordinary links in the tab order
  await page.getByTestId('nav-library').focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/#\/library$/)
  await expect(page.getByRole('heading', { name: 'Composer library' })).toBeVisible()
  await expect(page.getByTestId('library-catalog')).toContainText(/\d+ profiles · \d+ sources/)

  await page.getByLabel('Search').fill('bach.chorales')
  const list = page.getByTestId('profile-list')
  await expect(list.getByRole('link', { name: /four-part chorale/ })).toHaveCount(1)
  await expect(list.getByRole('link', { name: /Guillaume de Machaut/ })).toHaveCount(0)
  await list.getByRole('link', { name: /four-part chorale/ }).click()
  await expect(page).toHaveURL(/#\/library\/composer\.bach\.chorales$/)

  const detail = page.getByTestId('profile-detail')
  await expect(detail.getByRole('heading', { level: 2 })).toContainText('J. S. Bach')
  const sources = page.getByTestId('profile-sources')
  await expect(sources.getByRole('columnheader')).toHaveText(['Source', 'Licence / terms', 'Accessed', 'Stored in repo'])
  const corpus = sources.getByTestId('source-SRC-MUSIC21-CORPUS')
  await expect(corpus).toContainText('music21')
  await expect(corpus).toContainText('2026-12-09')
  await expect(corpus).toContainText('derived-data-only')

  // measured data cited by the claims, straight from the committed derived file
  const evidence = page.getByTestId('derived-evidence')
  await expect(evidence.first()).toBeVisible()
  await expect(evidence.filter({ hasText: 'stats.chorale_ruleset' })).toContainText('common_practice.chorale.parallel_fifths')
  await expect(evidence.filter({ hasText: 'stats.cadences_at_soprano_fermatas' })).toContainText('counts.authentic')

  // a citation jumps to its source row without leaving the screen
  await detail.getByRole('button', { name: 'Show source SRC-MUSIC21-CORPUS' }).first().click()
  await expect(page).toHaveURL(/#\/library\/composer\.bach\.chorales$/)
  await expect(corpus).toBeFocused()
  await page.screenshot({ path: `${SHOTS}/10-library.png`, fullPage: true })

  // a literature-only profile says so instead of showing measurements
  await page.getByLabel('Search').fill('')
  await page.getByTestId('profile-list').getByRole('link', { name: /^Guillaume de Machaut composer\.machaut composer/ }).click()
  await expect(page.getByTestId('no-measured-evidence')).toBeVisible()

  // evidence reports (docs/evidence) open as plain text
  const report = page.getByTestId('evidence-list').getByTestId('evidence-19-hindustani-raga')
  await report.locator('summary').click()
  await expect(report.locator('pre')).toContainText('Hindustani')

  expect(violations).toEqual([])
})

test('music history explorer orders profiles by their stated period', async ({ page }) => {
  const violations = cspViolations(page)
  await open(page, '#/explorer')
  const rows = page.getByTestId('explorer-rows').getByRole('link')
  await expect(rows.first()).toBeVisible()
  const names = await rows.evaluateAll(els => els.map(e => e.getAttribute('aria-label') ?? ''))
  const machaut = names.findIndex(n => n.startsWith('Guillaume de Machaut, composer'))
  const bach = names.findIndex(n => n.startsWith('Johann Sebastian Bach, composer'))
  const sakamoto = names.findIndex(n => n.startsWith('Ryuichi Sakamoto'))
  expect(machaut).toBeGreaterThanOrEqual(0)
  expect(machaut).toBeLessThan(bach)
  expect(bach).toBeLessThan(sakamoto)
  // rāg work groups state no period of their own: listed, not placed
  await expect(page.getByTestId('explorer-undated')).toContainText('Rāg Yaman')

  await page.getByLabel('Kind').selectOption('culture')
  await expect(rows).toHaveCount(1)
  await page.screenshot({ path: `${SHOTS}/11-explorer.png`, fullPage: true })
  await rows.first().click()
  await expect(page).toHaveURL(/#\/library\/culture\.hindustani$/)
  await expect(page.getByTestId('profile-detail')).toContainText('rāg')
  expect(violations).toEqual([])
})

test('asset browser searches the local registry and shows ids, never paths', async ({ page }) => {
  const violations = cspViolations(page)
  await open(page, '#/assets')
  await expect(page.getByTestId('assets-total')).toHaveText('2 found')
  await page.getByLabel('Search name').fill('kick')
  await expect(page.getByTestId('assets-total')).toHaveText('1 found')
  const item = page.getByTestId('asset-list').getByRole('link')
  await expect(item).toHaveCount(1)
  await item.click()
  await expect(page).toHaveURL(/#\/assets\/audio_[0-9a-f]{20}$/)
  const detail = page.getByTestId('asset-detail')
  await expect(detail).toContainText(/audio_[0-9a-f]{20}/)
  await expect(detail).toContainText('audio')
  await expect(page.getByText(/None reported/)).toBeVisible()
  await expectNoLocalPaths(page)
  await expect(page.locator('body')).not.toContainText('drums') // the root's layout stays private too
  await page.getByLabel('Kind').selectOption('vst3')
  await expect(page.getByTestId('assets-total')).toHaveText('0 found')
  await page.screenshot({ path: `${SHOTS}/12-assets.png`, fullPage: true })
  expect(violations).toEqual([])
})

test('composition analysis shows the measurements of a render', async ({ page }) => {
  const violations = cspViolations(page)
  await open(page, '#/studio')
  await expect(page.getByTestId('check-status')).toContainText('no errors')
  await page.getByLabel('Render rate (Hz)').selectOption('22050')
  await page.getByTestId('render-button').click()
  await expect(page.getByTestId('job-state')).toHaveText('completed', { timeout: 120_000 })

  await page.getByTestId('preview-analysis-link').click()
  await expect(page).toHaveURL(/#\/analysis\/[0-9a-f]{32}$/)
  const results = page.getByTestId('analysis-results')
  await expect(results.getByRole('heading', { level: 2 })).toContainText('render')
  const metrics = page.getByTestId('analysis-metrics')
  await expect(metrics).toContainText('Peak')
  await expect(metrics).toContainText('22050')
  await expect(metrics).toContainText('dBFS')
  const report = page.getByTestId('render-report')
  await expect(report).toContainText('musicascript-standalone')
  await expect(report).toContainText('Safety gain')
  await expect(page.getByRole('combobox', { name: 'Job' })).toHaveValue(/^[0-9a-f]{32}$/)
  await page.screenshot({ path: `${SHOTS}/13-analysis.png`, fullPage: true })
  expect(violations).toEqual([])
})

test('rendering settings change the Studio render rate and list server limits', async ({ page }) => {
  const violations = cspViolations(page)
  await open(page, '#/settings')
  await page.getByLabel('Render sample rate (Hz)').selectOption('44100')
  await expect(page.getByTestId('settings-runtimes')).toContainText('standalone: available')
  const limits = page.getByTestId('settings-limits')
  await expect(limits.getByRole('row', { name: /Output ceiling/ })).toContainText('-1 dBFS')
  await expect(limits.getByRole('row', { name: /Render job timeout/ })).toContainText('11 min')
  await page.screenshot({ path: `${SHOTS}/14-settings.png`, fullPage: true })
  await page.getByTestId('nav-studio').click()
  await expect(page.getByLabel('Render rate (Hz)')).toHaveValue('44100')
  expect(violations).toEqual([])
})

test('project history filters, pages and reopens a job in the Studio', async ({ page }) => {
  const violations = cspViolations(page)
  await open(page, '#/studio')
  await page.getByRole('link', { name: 'All jobs' }).click()
  await expect(page).toHaveURL(/#\/history$/)
  const table = page.getByTestId('history-table')
  await expect(table.getByRole('row').nth(1)).toBeVisible()
  await expect(page.getByTestId('history-range')).toHaveText(/^1–\d+ of \d+$/)

  await page.getByLabel('Kind').selectOption('render')
  await expect(page.locator('[data-testid^="history-row-"]').first()).toBeVisible()
  await expect(page.locator('[data-testid="history-row-compose"]')).toHaveCount(0)
  await page.getByLabel('Status').selectOption('cancelled')
  await expect(page.getByText('No jobs match.')).toBeVisible()
  await page.getByLabel('Status').selectOption('completed')
  const row = page.getByTestId('history-row-render').first()
  await expect(row).toContainText('completed')
  await page.screenshot({ path: `${SHOTS}/15-history.png`, fullPage: true })

  await row.getByRole('button', { name: /^Open render job/ }).click()
  await expect(page).toHaveURL(/#\/studio$/)
  await expect(page.getByTestId('audio')).toHaveAttribute('src', /\/mix\.wav$/)
  await expect(page.getByTestId('editor')).toHaveValue(/piece "/)
  expect(violations).toEqual([])
})

test('system diagnostics report what the backend detects', async ({ page }) => {
  const violations = cspViolations(page)
  await open(page, '#/diagnostics')
  await expect(page.getByTestId('diag-versions')).toContainText('music_ir_schema')
  await expect(page.getByTestId('diag-runtimes')).toContainText('runtime standalone: available')
  await expect(page.getByTestId('diag-runtimes')).toContainText('plugin host pedalboard')
  await expect(page.getByTestId('diag-deps')).toContainText('numpy')
  const storage = page.getByTestId('diag-storage')
  await expect(storage).toContainText('Disk free')
  await expect(storage).toContainText('2 assets')
  await expect(storage).toContainText('0 errors')
  await expectNoLocalPaths(page)
  await page.screenshot({ path: `${SHOTS}/16-diagnostics.png`, fullPage: true })
  expect(violations).toEqual([])
})
