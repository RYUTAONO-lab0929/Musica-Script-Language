import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import EditorPanel from '~/components/EditorPanel.vue'
import ComposePanel from '~/components/ComposePanel.vue'
import HistoryPanel from '~/components/HistoryPanel.vue'
import JobPanel from '~/components/JobPanel.vue'
import PreviewPanel from '~/components/PreviewPanel.vue'
import { API_KEY } from '~/composables/useApi'
import { STUDIO_KEY } from '~/composables/useStudio'
import { ApiError, createApi, type Api } from '~/lib/api'
import { createStudio, renderWarnings } from '~/lib/studio'
import type { Diagnostics, Job, MusicIR } from '~/lib/types'

const DIAG: Diagnostics = {
  api_version: '0.2.0',
  versions: { music_ir_schema: '0.4.0' },
  providers: [{ name: 'rule-based', available: true, enabled: true, is_ai: false, paid_api: false }],
  default_provider: 'rule-based',
  limits: { max_prompt_chars: 4000, max_compose_iters: 6, sample_rates: [22050, 48000], max_duration_s: 1200 },
}
const IR = { title: 'x', duration: 1, tracks: [], buses: [] } as unknown as MusicIR

function job(over: Partial<Job>): Job {
  return {
    id: 'a'.repeat(32),
    kind: 'render',
    status: 'completed',
    created_at: 0,
    started_at: 0,
    finished_at: 1,
    progress: null,
    provider: null,
    iterations: null,
    analysis_summary: { duration_s: 1 },
    result: {},
    error: null,
    files: null,
    url: '',
    ...over,
  }
}

function fakeApi(over: Partial<Api> = {}): Api {
  const real = createApi('http://127.0.0.1:8765', async () => {
    throw new Error('unexpected network call')
  })
  return {
    ...real,
    diagnostics: vi.fn(async () => DIAG),
    history: vi.fn(async () => ({ total: 0, limit: 20, offset: 0, jobs: [] })),
    check: vi.fn(async () => ({ ok: true, diagnostics: [] })),
    ...over,
  }
}

describe('studio', () => {
  it('compose: submits, polls, then loads source, IR, audio and spectrogram', async () => {
    const files = {
      mix: '/jobs/c/files/piece.wav',
      stems: { a: '/jobs/c/files/stems/a.wav' },
      ir: '/jobs/c/files/piece.ir.json',
      source: '/jobs/c/files/piece.msc',
    }
    const states = [job({ kind: 'compose', status: 'running' }), job({ kind: 'compose', files, result: { ok: true, ai_generated: false } })]
    const api = fakeApi({
      compose: vi.fn(async () => job({ kind: 'compose', status: 'queued' })),
      job: vi.fn(async () => states.shift()!),
      text: vi.fn(async () => 'piece "composed" {}'),
      ir: vi.fn(async () => IR),
      analyze: vi.fn(async () => ({
        job_id: 'c', file: 'piece.wav', analysis: null, analysis_note: null,
        spectrogram: { sample_rate: 1, frame_times_s: [0], band_edges_hz: [1, 2], db: [[0]], db_floor: -120, method: 'm' },
      })),
    })
    const s = createStudio(api, { pollIntervalMs: 0 })
    await s.init()
    s.state.compose.prompt = '  a slow waltz  '
    await s.compose()
    expect(api.compose).toHaveBeenCalledWith({ prompt: 'a slow waltz', provider: 'rule-based', max_iters: 3, sample_rate: 48000 })
    expect(s.state.source).toBe('piece "composed" {}')
    expect(s.state.output?.mixUrl).toBe('http://127.0.0.1:8765/jobs/c/files/piece.wav')
    expect(s.state.output?.stems).toEqual([{ name: 'a', url: 'http://127.0.0.1:8765/jobs/c/files/stems/a.wav' }])
    expect(s.state.output?.ir).toEqual(IR)
    expect(s.state.output?.spectrogram?.db).toEqual([[0]])
    expect(s.state.output?.aiGenerated).toBe(false)
    expect(s.state.busy).toBe(false)
    s.dispose()
  })

  it('render: keeps the editor text and shows compile diagnostics of a failed job', async () => {
    const diag = { code: 'MS100', severity: 'error', message: 'bad', line: 2, column: 3, hint: null }
    const api = fakeApi({
      render: vi.fn(async () => job({ status: 'queued' })),
      job: vi.fn(async () => job({ status: 'failed', error: { type: 'MusicaError', message: 'bad', diagnostics: [diag] } })),
    })
    const s = createStudio(api, { pollIntervalMs: 0 })
    s.state.source = 'mine'
    s.state.renderSampleRate = 22050
    await s.render()
    expect(api.render).toHaveBeenCalledWith('mine', 22050)
    expect(s.state.source).toBe('mine')
    expect(s.state.jobError).toBe('render job failed: bad')
    expect(s.state.diagnostics).toEqual([diag])
    expect(s.state.output).toBeNull()
  })

  it('reports an unreachable backend', async () => {
    const s = createStudio(createApi('http://127.0.0.1:1', async () => {
      throw new TypeError('fetch failed')
    }))
    await s.init()
    expect(s.state.backend).toBeNull()
    expect(s.state.backendError).toContain('cannot reach')
  })

  it('ignores stale check responses', async () => {
    let release: (v: { ok: boolean, diagnostics: [] }) => void = () => {}
    const slow = new Promise<{ ok: boolean, diagnostics: [] }>((r) => {
      release = r
    })
    const diag = { code: 'MS100', severity: 'error', message: 'x', line: 1, column: 1, hint: null }
    const check = vi.fn()
      .mockImplementationOnce(() => slow)
      .mockImplementationOnce(async () => ({ ok: false, diagnostics: [diag] }))
    const s = createStudio(fakeApi({ check }))
    const first = s.check()
    await s.check()
    release({ ok: true, diagnostics: [] })
    await first
    expect(s.state.diagnostics).toEqual([diag])
  })
})

describe('EditorPanel', () => {
  it('lists backend diagnostics, marks the gutter and blocks rendering on errors', async () => {
    const s = createStudio(fakeApi())
    s.state.backend = DIAG
    s.state.source = 'piece "x" {\n  part a on nope { at 0s: C4:1b }\n}\n'
    s.state.diagnostics = [{ code: 'MS100', severity: 'error', message: 'unexpected COLON \':\'', line: 2, column: 29, hint: null }]
    const w = mount(EditorPanel, { global: { provide: { [STUDIO_KEY as symbol]: s } } })
    await nextTick()
    expect(w.get('[data-testid="diagnostics"]').text()).toContain('2:29')
    expect(w.get('[data-testid="diagnostics"]').text()).toContain('unexpected COLON \':\'')
    expect(w.findAll('.ln')[1]!.classes()).toContain('error')
    expect(w.get('[data-testid="render-button"]').attributes('disabled')).toBeDefined()
    expect(w.get('textarea').attributes('aria-invalid')).toBe('true')

    await w.get('.diags button').trigger('click')
    expect(s.state.reveal).toMatchObject({ line: 2, column: 29 })

    s.state.diagnostics = []
    await nextTick()
    expect(w.get('[data-testid="render-button"]').attributes('disabled')).toBeUndefined()
    expect(w.get('[data-testid="check-status"]').text()).toContain('no errors')
    w.unmount()
  })

  it('debounces /check while typing', async () => {
    vi.useFakeTimers()
    const check = vi.fn(async () => ({ ok: true, diagnostics: [] }))
    const s = createStudio(fakeApi({ check }), { checkDelayMs: 300 })
    s.state.backend = DIAG
    const w = mount(EditorPanel, { global: { provide: { [STUDIO_KEY as symbol]: s } } })
    const ta = w.get('textarea')
    await ta.setValue('piece "a" {}')
    await ta.setValue('piece "ab" {}')
    expect(check).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(300)
    expect(check).toHaveBeenCalledTimes(1)
    expect(check).toHaveBeenCalledWith('piece "ab" {}')
    vi.useRealTimers()
    w.unmount()
  })
})

describe('history (#81)', () => {
  const hist = { id: 'b'.repeat(32), kind: 'render', status: 'completed', created_at: 0 }
  const opened = job({ id: 'b'.repeat(32), files: { mix: null, stems: {}, ir: null, source: '/jobs/b/files/piece.msc' } })

  it('asks before replacing unsaved editor changes, and keeps them when declined', async () => {
    const confirmDiscard = vi.fn(() => false)
    const api = fakeApi({ job: vi.fn(async () => opened), text: vi.fn(async () => 'from history') })
    const s = createStudio(api, { confirmDiscard, checkDelayMs: 0 })
    s.setSource('my unsaved edit')
    await s.openHistoryItem(hist.id)
    expect(confirmDiscard).toHaveBeenCalledTimes(1)
    expect(api.text).not.toHaveBeenCalled()
    expect(s.state.source).toBe('my unsaved edit')

    confirmDiscard.mockReturnValue(true)
    await s.openHistoryItem(hist.id)
    expect(s.state.source).toBe('from history')
    expect(s.hasUnsavedSource()).toBe(false)
    s.dispose()
  })

  it('does not ask when the editor text is unchanged or was already rendered', async () => {
    const confirmDiscard = vi.fn(() => false)
    const api = fakeApi({
      job: vi.fn(async () => opened),
      text: vi.fn(async () => 'from history'),
      render: vi.fn(async () => job({ status: 'failed', error: { type: 'X', message: 'no' } })),
    })
    const s = createStudio(api, { confirmDiscard, pollIntervalMs: 0 })
    expect(s.hasUnsavedSource()).toBe(false) // the default sketch
    s.state.source = 'rendered text'
    await s.render() // the render job keeps a copy of this text
    expect(s.hasUnsavedSource()).toBe(false)
    await s.openHistoryItem(hist.id)
    expect(confirmDiscard).not.toHaveBeenCalled()
    expect(s.state.source).toBe('from history')
  })

  it('refuses to open history while a job runs, so the running job cannot overwrite it', async () => {
    let finish: (j: Job) => void = () => {}
    const composeFiles = { mix: '/jobs/c/files/piece.wav', stems: {}, ir: null, source: '/jobs/c/files/piece.msc' }
    const api = fakeApi({
      compose: vi.fn(async () => job({ kind: 'compose', status: 'queued' })),
      job: vi.fn()
        .mockImplementationOnce(() => new Promise<Job>((r) => {
          finish = r
        })),
      text: vi.fn(async () => 'composed'),
      analyze: vi.fn(async () => { throw new Error('skip') }),
    })
    const s = createStudio(api, { pollIntervalMs: 0, confirmDiscard: () => true })
    const composing = s.compose()
    await nextTick()
    expect(s.state.busy).toBe(true)
    await s.openHistoryItem(hist.id)
    expect(s.state.notice).toContain('running job')
    expect(api.job).toHaveBeenCalledTimes(1) // only the compose poll
    finish(job({ kind: 'compose', files: composeFiles, result: { ok: true } }))
    await composing
    expect(s.state.source).toBe('composed')
  })

  it('HistoryPanel disables the items while busy', async () => {
    const s = createStudio(fakeApi())
    s.state.history = [hist as never]
    const w = mount(HistoryPanel, { global: { provide: { [STUDIO_KEY as symbol]: s } } })
    expect(w.get('button.item').attributes('disabled')).toBeUndefined()
    s.state.busy = true
    await nextTick()
    expect(w.get('button.item').attributes('disabled')).toBeDefined()
    expect(w.find('[data-testid="history-busy"]').exists()).toBe(true)
    w.unmount()
  })
})

describe('render gate (#81)', () => {
  const diag = { code: 'MS100', severity: 'error', message: 'x', line: 1, column: 1, hint: null }

  it('checks text still inside the debounce before submitting, and refuses it on errors', async () => {
    vi.useFakeTimers()
    const check = vi.fn(async (src: string) => ({ ok: !src.includes(':'), diagnostics: src.includes(':') ? [diag] : [] }))
    const api = fakeApi({ check, render: vi.fn(async () => job({ status: 'failed' })) })
    const s = createStudio(api, { checkDelayMs: 300, pollIntervalMs: 0 })
    s.state.backend = DIAG
    s.state.diagnostics = [] // stale: from the previous, valid text
    s.setSource('tempo 90 :')
    await s.render()
    expect(check).toHaveBeenCalledWith('tempo 90 :')
    expect(api.render).not.toHaveBeenCalled()
    expect(s.state.notice).toContain('fix the errors')
    await vi.advanceTimersByTimeAsync(300)
    expect(check).toHaveBeenCalledTimes(1) // the debounced check was flushed, not repeated

    s.setSource('tempo 90')
    await s.render()
    expect(api.render).toHaveBeenCalledWith('tempo 90', 48000)
    vi.useRealTimers()
    s.dispose()
  })

  it('waits for an in-flight check instead of trusting its stale diagnostics', async () => {
    let release: (v: { ok: boolean, diagnostics: never[] }) => void = () => {}
    const check = vi.fn()
      .mockImplementationOnce(() => new Promise((r) => {
        release = r
      }))
      .mockImplementationOnce(async () => ({ ok: false, diagnostics: [diag] }))
    const api = fakeApi({ check, render: vi.fn(async () => job({})) })
    const s = createStudio(api, { pollIntervalMs: 0 })
    s.state.source = 'bad'
    const inflight = s.check()
    expect(s.state.checking).toBe(true)
    await s.render()
    expect(check).toHaveBeenCalledTimes(2)
    expect(api.render).not.toHaveBeenCalled()
    release({ ok: true, diagnostics: [] })
    await inflight
    expect(s.state.diagnostics).toEqual([diag])
  })

  it('Ctrl+Enter inside the debounce goes through the same gate', async () => {
    vi.useFakeTimers()
    const check = vi.fn(async () => ({ ok: false, diagnostics: [diag] }))
    const api = fakeApi({ check, render: vi.fn(async () => job({})) })
    const s = createStudio(api, { checkDelayMs: 300 })
    s.state.backend = DIAG
    const w = mount(EditorPanel, { global: { provide: { [STUDIO_KEY as symbol]: s } } })
    const ta = w.get('textarea')
    await ta.setValue('broken :')
    await ta.trigger('keydown', { key: 'Enter', ctrlKey: true })
    await vi.advanceTimersByTimeAsync(0)
    expect(check).toHaveBeenCalledWith('broken :')
    expect(api.render).not.toHaveBeenCalled()
    vi.useRealTimers()
    w.unmount()
  })
})

describe('EditorPanel live region (#81)', () => {
  it('announces only the check outcome, not "checking…" on every keystroke', async () => {
    const s = createStudio(fakeApi())
    s.state.backend = DIAG
    const w = mount(EditorPanel, { global: { provide: { [STUDIO_KEY as symbol]: s } } })
    const live = w.get('[data-testid="check-announcement"]')
    expect(live.attributes('aria-live')).toBe('polite')
    expect(live.text()).toBe('No errors')
    s.state.checking = true
    await nextTick()
    expect(w.get('[data-testid="check-status"]').text()).toContain('checking')
    expect(live.text()).toBe('No errors')
    s.state.checking = false
    s.state.diagnostics = [{ code: 'MS100', severity: 'error', message: 'x', line: 1, column: 1, hint: null }]
    await nextTick()
    expect(live.text()).toBe('1 error')
    // the visual status is not a second live region
    expect(w.findAll('[aria-live]')).toHaveLength(1)
    w.unmount()
  })
})

describe('PreviewPanel stems (#81)', () => {
  it('links stems without the cross-origin-ignored download attribute', async () => {
    const s = createStudio(fakeApi())
    s.state.output = {
      jobId: 'c'.repeat(32), kind: 'render', mixUrl: 'http://127.0.0.1:8765/jobs/c/files/mix.wav',
      stems: [{ name: 'a', url: 'http://127.0.0.1:8765/jobs/c/files/stems/a.wav' }],
      summary: null, ir: null, irError: null, spectrogram: null, spectrogramError: null, composeOk: null, aiGenerated: null,
    }
    const w = mount(PreviewPanel, { global: { provide: { [STUDIO_KEY as symbol]: s } } })
    const a = w.get('[data-testid="stem-link"]')
    expect(a.attributes('href')).toBe('http://127.0.0.1:8765/jobs/c/files/stems/a.wav')
    expect(a.attributes('download')).toBeUndefined()
    w.unmount()
  })
})

describe('review follow-ups (#126)', () => {
  const diag = { code: 'MS100', severity: 'error', message: 'x', line: 1, column: 1, hint: null }
  const bad = (src: string) => src.includes(':')
  function deferred<T>() {
    let resolve: (v: T) => void = () => {}
    const promise = new Promise<T>((r) => {
      resolve = r
    })
    return { promise, resolve }
  }

  it('submits exactly the checked text when the source changes during the pre-render check', async () => {
    const gate = deferred<{ ok: boolean, diagnostics: never[] }>()
    const check = vi.fn().mockImplementationOnce(() => gate.promise)
    const api = fakeApi({ check, render: vi.fn(async () => job({})) })
    const s = createStudio(api, { pollIntervalMs: 0, checkDelayMs: 10_000 })
    s.state.source = 'good'
    const rendering = s.render()
    s.setSource('typed during check :') // unchecked, and would have errors
    gate.resolve({ ok: true, diagnostics: [] })
    await rendering
    expect(api.render).toHaveBeenCalledTimes(1)
    expect(api.render).toHaveBeenCalledWith('good', 48000)
    expect(s.hasUnsavedSource()).toBe(true) // the newer text is not what was rendered
    s.dispose()
  })

  it('does not trust older diagnostics when the debounce fires during an in-flight check', async () => {
    vi.useFakeTimers()
    const first = deferred<{ ok: boolean, diagnostics: never[] }>()
    const check = vi.fn()
      .mockImplementationOnce(() => first.promise) // /check of the old, valid text
      .mockImplementation(async (src: string) => ({ ok: !bad(src), diagnostics: bad(src) ? [diag] : [] }))
    const api = fakeApi({ check, render: vi.fn(async () => job({})) })
    const s = createStudio(api, { pollIntervalMs: 0, checkDelayMs: 300 })
    s.state.source = 'old'
    void s.check()
    s.setSource('new :')
    await vi.advanceTimersByTimeAsync(300) // debounce fires: second /check, supersedes the first
    first.resolve({ ok: true, diagnostics: [] })
    await s.render()
    expect(check).toHaveBeenLastCalledWith('new :')
    expect(api.render).not.toHaveBeenCalled()
    expect(s.state.diagnostics).toEqual([diag])
    vi.useRealTimers()
    s.dispose()
  })

  it('blocks the render when /check fails', async () => {
    const api = fakeApi({
      check: vi.fn(async () => { throw new Error('boom') }),
      render: vi.fn(async () => job({})),
    })
    const s = createStudio(api, { pollIntervalMs: 0 })
    s.state.source = 'x'
    await s.render()
    expect(api.render).not.toHaveBeenCalled()
    expect(s.state.notice).toContain('cannot check')
    expect(s.state.checkError).toContain('boom')
    // and again with the failure already shown for this text: the failed /check is retried (#134)
    await s.render()
    expect(api.check).toHaveBeenCalledTimes(2)
    expect(api.render).not.toHaveBeenCalled()
  })

  it('does not abort a compose started while the pre-render check runs', async () => {
    const gate = deferred<{ ok: boolean, diagnostics: never[] }>()
    const poll = deferred<Job>()
    const api = fakeApi({
      check: vi.fn().mockImplementationOnce(() => gate.promise),
      compose: vi.fn(async () => job({ kind: 'compose', status: 'queued' })),
      job: vi.fn(() => poll.promise),
      render: vi.fn(async () => job({})),
    })
    const s = createStudio(api, { pollIntervalMs: 0 })
    const rendering = s.render()
    const composing = s.compose()
    await nextTick()
    gate.resolve({ ok: true, diagnostics: [] })
    await rendering
    expect(api.render).not.toHaveBeenCalled()
    expect(s.state.busy).toBe(true)
    poll.resolve(job({ kind: 'compose', status: 'failed', error: { type: 'X', message: 'nope' } }))
    await composing
    expect(s.state.jobError).toBe('compose job failed: nope') // the compose was not aborted
  })

  it('history: keeps text typed while the job loads, and does not ask when the job has no source', async () => {
    const text = deferred<string>()
    const confirmDiscard = vi.fn(() => true)
    const withSource = job({ id: 'b'.repeat(32), files: { mix: null, stems: {}, ir: null, source: '/s.msc' } })
    const api = fakeApi({ job: vi.fn(async () => withSource), text: vi.fn(() => text.promise) })
    const s = createStudio(api, { confirmDiscard })
    s.state.source = 'unsaved'
    const opening = s.openHistoryItem(withSource.id)
    await vi.waitFor(() => expect(api.text).toHaveBeenCalled())
    s.state.source = 'typed while loading'
    text.resolve('from history')
    await opening
    expect(s.state.source).toBe('typed while loading')
    expect(s.state.notice).toContain('kept your edits')

    const noSource = job({ id: 'c'.repeat(32), status: 'failed', error: { type: 'X', message: 'e' } })
    vi.mocked(api.job).mockResolvedValueOnce(noSource)
    confirmDiscard.mockClear()
    await s.openHistoryItem(noSource.id)
    expect(confirmDiscard).not.toHaveBeenCalled()
    expect(s.state.source).toBe('typed while loading')
  })
})

describe('studio races (#134)', () => {
  const ok = { ok: true, diagnostics: [] as never[] }
  function deferred<T>() {
    let resolve: (v: T) => void = () => {}
    let reject: (e: unknown) => void = () => {}
    const promise = new Promise<T>((res, rej) => {
      resolve = res
      reject = rej
    })
    return { promise, resolve, reject }
  }
  const withSource = (id: string) =>
    job({ id, files: { mix: null, stems: {}, ir: null, source: `/jobs/${id}/files/piece.msc` } })

  it('1: retries a failed /check, so rendering works again once the backend recovers', async () => {
    const first = deferred<typeof ok>()
    const second = deferred<typeof ok>()
    const check = vi.fn()
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise)
    const api = fakeApi({ check, render: vi.fn(async () => job({})) })
    const s = createStudio(api, { pollIntervalMs: 0 })
    s.state.source = 'x'

    const failing = s.render()
    first.reject(new Error('backend down'))
    await failing
    expect(api.render).not.toHaveBeenCalled()
    expect(s.state.checkError).toContain('backend down')
    expect(s.state.notice).toContain('cannot check')

    const retrying = s.render() // same text, failure on record: /check again, not the old error
    expect(check).toHaveBeenCalledTimes(2)
    second.resolve(ok)
    await retrying
    expect(s.state.checkError).toBeNull()
    expect(api.render).toHaveBeenCalledWith('x', 48000)
  })

  it('1: still reuses a successful check of the same text', async () => {
    const api = fakeApi({ render: vi.fn(async () => job({ status: 'failed' })) })
    const s = createStudio(api, { pollIntervalMs: 0 })
    s.state.source = 'x'
    await s.check()
    await s.render()
    expect(api.check).toHaveBeenCalledTimes(1)
    expect(api.render).toHaveBeenCalledTimes(1)
  })

  it('2: refuses to open a history item while the pre-render check runs', async () => {
    const gate = deferred<typeof ok>()
    const api = fakeApi({
      check: vi.fn().mockImplementationOnce(() => gate.promise),
      job: vi.fn(async () => withSource('b'.repeat(32))),
      text: vi.fn(async () => 'from history'),
      render: vi.fn(async () => job({ status: 'failed' })),
    })
    const s = createStudio(api, { pollIntervalMs: 0, confirmDiscard: () => true })
    s.state.source = 'mine'
    const rendering = s.render()
    await s.openHistoryItem('b'.repeat(32))
    expect(s.state.notice).toContain('render is starting')
    expect(api.job).not.toHaveBeenCalled()
    gate.resolve(ok)
    await rendering
    expect(api.render).toHaveBeenCalledWith('mine', 48000)
    expect(s.state.source).toBe('mine')
  })

  it('2: refuses to render while a history item loads (job fetch and file loading)', async () => {
    const fetched = deferred<Job>()
    const text = deferred<string>()
    const opened = withSource('b'.repeat(32))
    const api = fakeApi({
      job: vi.fn(() => fetched.promise),
      text: vi.fn(() => text.promise),
      render: vi.fn(async () => job({ status: 'failed' })),
    })
    const s = createStudio(api, { pollIntervalMs: 0, confirmDiscard: () => true })
    const opening = s.openHistoryItem(opened.id)

    await s.render() // while GET /jobs/{id} is pending
    expect(s.state.notice).toContain('finish loading')
    fetched.resolve(opened)
    await vi.waitFor(() => expect(api.text).toHaveBeenCalled())
    s.state.notice = null
    await s.render() // while the job's source is being fetched
    expect(s.state.notice).toContain('finish loading')
    expect(api.check).not.toHaveBeenCalled()
    expect(api.render).not.toHaveBeenCalled()

    text.resolve('from history')
    await opening
    expect(s.state.source).toBe('from history')
    await s.render() // allowed again, and renders the text the editor shows
    expect(api.render).toHaveBeenCalledWith('from history', 48000)
  })

  it('3: skips the render when a compose finished during the pre-render check', async () => {
    const gate = deferred<typeof ok>()
    const files = { mix: '/jobs/c/files/piece.wav', stems: {}, ir: null, source: '/jobs/c/files/piece.msc' }
    const composed = job({ id: 'c'.repeat(32), kind: 'compose', files, result: { ok: true } })
    const api = fakeApi({
      check: vi.fn().mockImplementationOnce(() => gate.promise).mockImplementation(async () => ok),
      compose: vi.fn(async () => job({ id: 'c'.repeat(32), kind: 'compose', status: 'queued' })),
      job: vi.fn(async () => composed),
      text: vi.fn(async () => 'composed'),
      analyze: vi.fn(async () => { throw new Error('skip') }),
      render: vi.fn(async () => job({})),
    })
    const s = createStudio(api, { pollIntervalMs: 0 })
    s.state.source = 'old'
    const rendering = s.render()
    await s.compose() // starts and finishes while the render's /check is pending
    expect(s.state.source).toBe('composed')
    gate.resolve(ok)
    await rendering
    expect(api.render).not.toHaveBeenCalled()
    expect(s.state.output?.jobId).toBe('c'.repeat(32))
    expect(s.state.notice).toContain('not rendering the older text')
  })

  it('4: refuses a second history open while one loads, so the first guard stays in force', async () => {
    const textA = deferred<string>()
    const a = withSource('a'.repeat(32))
    const b = withSource('b'.repeat(32))
    const api = fakeApi({
      job: vi.fn(async (id: string) => (id === a.id ? a : b)),
      text: vi.fn().mockImplementationOnce(() => textA.promise).mockImplementation(async () => 'from b'),
    })
    const s = createStudio(api, { confirmDiscard: () => true })
    const openingA = s.openHistoryItem(a.id)
    await vi.waitFor(() => expect(api.text).toHaveBeenCalledTimes(1))
    await s.openHistoryItem(b.id) // back to back: refused, and cannot clear A's guard
    expect(s.state.notice).toContain('still opening')
    expect(api.job).toHaveBeenCalledTimes(1)
    s.state.source = 'typed while A loads'
    textA.resolve('from a')
    await openingA
    expect(s.state.source).toBe('typed while A loads')
    expect(s.state.notice).toContain('kept your edits')

    await s.openHistoryItem(b.id) // A finished: opening works again
    expect(s.state.source).toBe('from b')
  })

  it('2/4: HistoryPanel items and the render button are disabled while a job opens', async () => {
    const fetched = deferred<Job>()
    const api = fakeApi({ job: vi.fn(() => fetched.promise) })
    const s = createStudio(api)
    s.state.backend = DIAG
    s.state.history = [{ id: 'b'.repeat(32), kind: 'render', status: 'completed', created_at: 0 } as never]
    const provide = { [STUDIO_KEY as symbol]: s }
    const hist = mount(HistoryPanel, { global: { provide } })
    const editor = mount(EditorPanel, { global: { provide } })
    expect(hist.get('button.item').attributes('disabled')).toBeUndefined()
    expect(editor.get('[data-testid="render-button"]').attributes('disabled')).toBeUndefined()
    const opening = s.openHistoryItem('b'.repeat(32))
    await nextTick()
    expect(s.state.opening).toBe(true)
    expect(hist.get('button.item').attributes('disabled')).toBeDefined()
    expect(editor.get('[data-testid="render-button"]').attributes('disabled')).toBeDefined()
    fetched.resolve(job({ id: 'b'.repeat(32), status: 'failed', error: { type: 'X', message: 'e' } }))
    await opening
    await nextTick()
    expect(s.state.opening).toBe(false)
    expect(hist.get('button.item').attributes('disabled')).toBeUndefined()
    hist.unmount()
    editor.unmount()
  })

  it('4: the guard belongs to its own call: an unguarded (compose) load is not blocked by it', async () => {
    const s = createStudio(fakeApi({ text: vi.fn(async () => 'loaded') }))
    const files = { mix: null, stems: {}, ir: null, source: '/s.msc' }
    s.state.source = 'edited'
    await s.loadJob(job({ files }), true, 'what the user agreed to replace')
    expect(s.state.source).toBe('edited')
    await s.loadJob(job({ files }), true)
    expect(s.state.source).toBe('loaded')
  })
})

describe('studio follow-ups (#149)', () => {
  function deferred<T>() {
    let resolve: (v: T) => void = () => {}
    let reject: (e: unknown) => void = () => {}
    const promise = new Promise<T>((res, rej) => {
      resolve = res
      reject = rej
    })
    return { promise, resolve, reject }
  }
  const SPEC = { sample_rate: 1, frame_times_s: [0], band_edges_hz: [1, 2], db: [[0]], db_floor: -120, method: 'm' }
  const full = (id: string) => job({
    id,
    files: {
      mix: `/jobs/${id}/files/mix.wav`, stems: {}, ir: `/jobs/${id}/files/piece.ir.json`, source: `/jobs/${id}/files/piece.msc`,
    },
  })

  it('1: refuses to compose while a history item opens, and the compose button is disabled', async () => {
    const fetched = deferred<Job>()
    const opened = full('b'.repeat(32))
    const api = fakeApi({
      job: vi.fn(() => fetched.promise),
      text: vi.fn(async () => 'from history'),
      ir: vi.fn(async () => IR),
      analyze: vi.fn(async () => ({ job_id: 'b', file: 'mix.wav', analysis: null, analysis_note: null, spectrogram: SPEC })),
      compose: vi.fn(async () => job({ kind: 'compose', status: 'failed', error: { type: 'X', message: 'e' } })),
    })
    const s = createStudio(api, { pollIntervalMs: 0, confirmDiscard: () => true })
    s.state.backend = DIAG
    s.state.compose.prompt = 'a waltz'
    const w = mount(ComposePanel, { global: { provide: { [STUDIO_KEY as symbol]: s, [API_KEY as symbol]: api } } })
    const button = () => w.get('[data-testid="compose-button"]')
    expect(button().attributes('disabled')).toBeUndefined()

    const opening = s.openHistoryItem(opened.id)
    await nextTick()
    expect(button().attributes('disabled')).toBeDefined()
    await s.compose() // e.g. Enter in the form: the store refuses it too
    expect(api.compose).not.toHaveBeenCalled()
    expect(s.state.notice).toContain('before composing')

    fetched.resolve(opened)
    await opening
    await nextTick()
    expect(s.state.source).toBe('from history')
    expect(s.state.job?.id).toBe(opened.id)
    expect(button().attributes('disabled')).toBeUndefined()
    await s.compose()
    expect(api.compose).toHaveBeenCalledTimes(1)
    w.unmount()
  })

  it('2: "opening" ends with the source swap, not with the IR and /analyze', async () => {
    const text = deferred<string>()
    const ir = deferred<MusicIR>()
    const analyze = deferred<never>()
    const opened = full('b'.repeat(32))
    const api = fakeApi({
      job: vi.fn(async (id: string) => (id === opened.id ? opened : job({ status: 'failed' }))),
      text: vi.fn(() => text.promise),
      ir: vi.fn(() => ir.promise),
      analyze: vi.fn(() => analyze.promise),
      render: vi.fn(async () => job({ status: 'queued' })),
    })
    const s = createStudio(api, { pollIntervalMs: 0, confirmDiscard: () => true })
    const opening = s.openHistoryItem(opened.id)
    await vi.waitFor(() => expect(api.text).toHaveBeenCalled())
    expect(s.state.opening).toBe(true) // the source is not in the editor yet
    await s.render()
    expect(api.render).not.toHaveBeenCalled()

    text.resolve('from history')
    await vi.waitFor(() => expect(s.state.opening).toBe(false))
    expect(s.state.source).toBe('from history')
    expect(s.state.output?.jobId).toBe(opened.id)
    expect(s.state.output?.ir).toBeNull() // IR and spectrogram are still loading
    s.state.notice = null
    await s.render() // no longer waits for them (/analyze can queue for 30 s on the server)
    expect(s.state.notice).toBeNull()
    expect(api.render).toHaveBeenCalledWith('from history', 48000)

    ir.resolve(IR)
    analyze.reject(new Error('busy'))
    await opening
    expect(s.state.output?.ir).toEqual(IR)
    expect(s.state.output?.spectrogramError).toBe('busy')
    expect(s.state.opening).toBe(false)
  })

  it('2: a compose after the swap keeps its own output when the opened job\'s IR arrives late', async () => {
    const ir = deferred<MusicIR>()
    const opened = full('b'.repeat(32))
    const composed = job({
      id: 'c'.repeat(32), kind: 'compose', result: { ok: true },
      files: { mix: '/jobs/c/files/piece.wav', stems: {}, ir: null, source: '/jobs/c/files/piece.msc' },
    })
    const api = fakeApi({
      job: vi.fn(async (id: string) => (id === opened.id ? opened : composed)),
      text: vi.fn(async (url: string) => (url.includes(opened.id) ? 'from history' : 'composed')),
      ir: vi.fn(() => ir.promise),
      analyze: vi.fn(async () => { throw new Error('skip') }),
      compose: vi.fn(async () => job({ id: composed.id, kind: 'compose', status: 'queued' })),
    })
    const s = createStudio(api, { pollIntervalMs: 0, confirmDiscard: () => true })
    s.state.compose.prompt = 'a waltz'
    const opening = s.openHistoryItem(opened.id)
    await vi.waitFor(() => expect(s.state.opening).toBe(false))
    await s.compose()
    expect(api.compose).toHaveBeenCalledTimes(1)
    expect(s.state.source).toBe('composed')
    expect(s.state.output?.jobId).toBe(composed.id)
    expect(s.state.notice).toBeNull()

    ir.resolve(IR) // the opened job's IR goes to its own (no longer shown) output
    await opening
    expect(s.state.output?.jobId).toBe(composed.id)
    expect(s.state.output?.ir).toBeNull()
    expect(s.state.output?.irError).toBe('this job has no Music IR file')
    expect(s.state.source).toBe('composed')
    expect(s.state.job?.id).toBe(composed.id)
  })

  it('2: "opening" also ends when the source cannot be fetched or the job has none', async () => {
    const text = deferred<string>()
    const ir = deferred<MusicIR>()
    const opened = full('b'.repeat(32))
    const noSource = job({ id: 'd'.repeat(32), status: 'failed', error: { type: 'X', message: 'boom' } })
    const api = fakeApi({
      job: vi.fn(async (id: string) => (id === opened.id ? opened : noSource)),
      text: vi.fn(() => text.promise),
      ir: vi.fn(() => ir.promise),
      analyze: vi.fn(async () => { throw new Error('skip') }),
    })
    const s = createStudio(api, { confirmDiscard: () => true })
    s.state.source = 'mine'
    const opening = s.openHistoryItem(opened.id)
    await vi.waitFor(() => expect(api.text).toHaveBeenCalled())
    text.reject(new Error('gone'))
    await opening // returns without waiting for the IR: the open failed
    expect(s.state.opening).toBe(false)
    expect(s.state.jobError).toBe('gone')
    expect(s.state.source).toBe('mine')

    await s.openHistoryItem(noSource.id)
    expect(s.state.opening).toBe(false)
    expect(s.state.jobError).toBe('render job failed: boom')
    ir.resolve(IR)
  })

  it('3: renderWarnings reads result.render.warnings generically', () => {
    expect(renderWarnings(null)).toEqual([])
    expect(renderWarnings(job({ result: null }))).toEqual([])
    expect(renderWarnings(job({ result: { render: { warnings: 'not a list' } } }))).toEqual([])
    expect(renderWarnings(job({ result: { warnings: ['compile, not render'] } }))).toEqual([])
    expect(renderWarnings(job({
      result: { render: { warnings: ['any text the renderer adds', '', null, { message: 'as object' }, { code: 7 }] } },
    }))).toEqual(['any text the renderer adds', 'as object', '{"code":7}'])
  })

  it('3: JobPanel lists the render warnings of the finished job, and only of that job', async () => {
    const poll = deferred<Job>()
    const done = job({ result: { render: { warnings: ['first warning', 'second warning'] } } })
    const api = fakeApi({
      render: vi.fn(async () => job({ status: 'queued' })),
      job: vi.fn(() => poll.promise),
    })
    const s = createStudio(api, { pollIntervalMs: 0 })
    s.state.source = 'x'
    const w = mount(JobPanel, { global: { provide: { [STUDIO_KEY as symbol]: s } } })
    const rendering = s.render()
    await vi.waitFor(() => expect(api.job).toHaveBeenCalled())
    await nextTick()
    expect(w.find('[data-testid="render-warnings"]').exists()).toBe(false)
    poll.resolve(done)
    await rendering
    await nextTick()
    const list = w.get('[data-testid="render-warnings"]')
    expect(list.text()).toContain('Render warnings (2)')
    expect(list.findAll('li').map(li => li.text())).toEqual(['first warning', 'second warning'])

    s.state.job = job({ id: 'e'.repeat(32), result: { render: {} } }) // a later job without warnings
    await nextTick()
    expect(w.find('[data-testid="render-warnings"]').exists()).toBe(false)
    w.unmount()
  })
})

describe('a superseded /analyze (#170)', () => {
  function deferred<T>() {
    let resolve: (v: T) => void = () => {}
    let reject: (e: unknown) => void = () => {}
    const promise = new Promise<T>((res, rej) => {
      resolve = res
      reject = rej
    })
    return { promise, resolve, reject }
  }
  const SPEC = { sample_rate: 1, frame_times_s: [0], band_edges_hz: [1, 2], db: [[0]], db_floor: -120, method: 'm' }
  const superseded = () => new ApiError('superseded by a newer analysis request for another job', 409)
  const answer = (id: string) => ({ job_id: id, file: 'mix.wav', analysis: null, analysis_note: null, spectrogram: SPEC })
  type Answer = ReturnType<typeof answer>
  const withMix = (id: string) => job({
    id, files: { mix: `/jobs/${id}/files/mix.wav`, stems: {}, ir: null, source: null },
  })

  it('retries once while the output is still shown, and shows no error', async () => {
    const calls = [deferred<Answer>(), deferred<Answer>()]
    let n = 0
    const api = fakeApi({ analyze: vi.fn(() => calls[n++]!.promise) })
    const s = createStudio(api, { pollIntervalMs: 0 })
    const y = withMix('b'.repeat(32))
    const loading = s.loadJob(y, false)
    calls[0]!.reject(superseded()) // the Analysis view asked for another job meanwhile
    await vi.waitFor(() => expect(api.analyze).toHaveBeenCalledTimes(2))
    expect(s.state.output?.spectrogramError).toBeNull()
    calls[1]!.resolve(answer(y.id))
    await loading
    expect(api.analyze).toHaveBeenNthCalledWith(2, y.id)
    expect(s.state.output?.spectrogram).toEqual(SPEC)
    expect(s.state.output?.spectrogramError).toBeNull()
  })

  it('drops the 409 silently once another output is shown', async () => {
    const first = deferred<Answer>()
    const y = withMix('b'.repeat(32))
    const api = fakeApi({
      analyze: vi.fn((id: string) => (id === y.id ? first.promise : Promise.resolve(answer(id)))),
    })
    const s = createStudio(api, { pollIntervalMs: 0 })
    const loadingY = s.loadJob(y, false)
    const oldOutput = s.state.output!
    await s.loadJob(withMix('c'.repeat(32)), false) // a newer render replaced it
    first.reject(superseded())
    await loadingY
    expect(api.analyze).toHaveBeenCalledTimes(2) // Y was not retried
    expect(oldOutput.spectrogramError).toBeNull()
    expect(s.state.output?.jobId).toBe('c'.repeat(32))
    expect(s.state.output?.spectrogram).toEqual(SPEC)
    expect(s.state.output?.spectrogramError).toBeNull()
  })

  it('reports the error when the retry is superseded too', async () => {
    const api = fakeApi({ analyze: vi.fn(() => Promise.reject(superseded())) })
    const s = createStudio(api, { pollIntervalMs: 0 })
    await s.loadJob(withMix('b'.repeat(32)), false)
    expect(api.analyze).toHaveBeenCalledTimes(2)
    expect(s.state.output?.spectrogramError).toContain('superseded')
  })

  it('does not retry other errors, including the other 409', async () => {
    const api = fakeApi({ analyze: vi.fn(() => Promise.reject(new ApiError('job is running, not completed', 409))) })
    const s = createStudio(api, { pollIntervalMs: 0 })
    await s.loadJob(withMix('b'.repeat(32)), false)
    expect(api.analyze).toHaveBeenCalledTimes(1)
    expect(s.state.output?.spectrogramError).toBe('job is running, not completed')
  })

  describe('retrySpectrogram (#174)', () => {
    const ID = 'b'.repeat(32)
    async function failed(analyze: Api['analyze']) {
      const s = createStudio(fakeApi({ analyze }), { pollIntervalMs: 0 })
      await s.loadJob(withMix(ID), false)
      expect(s.state.output?.spectrogramError).not.toBeNull()
      return s
    }

    it('re-runs analyze for the shown output and clears the error', async () => {
      let n = 0
      const analyze = vi.fn(() => (++n <= 2 ? Promise.reject(superseded()) : Promise.resolve(answer(ID))))
      const s = await failed(analyze)
      expect(analyze).toHaveBeenCalledTimes(2) // the first try and analyzeShown's own retry
      await s.retrySpectrogram()
      expect(analyze).toHaveBeenCalledTimes(3)
      expect(analyze).toHaveBeenLastCalledWith(ID)
      expect(s.state.output?.spectrogram).toEqual(SPEC)
      expect(s.state.output?.spectrogramError).toBeNull()
      expect(s.state.retryingFor).toBeNull()
    })

    it('shows the new error when it fails again', async () => {
      const analyze = vi.fn(() => Promise.reject(new ApiError('boom', 500)))
      const s = await failed(analyze)
      await s.retrySpectrogram()
      expect(analyze).toHaveBeenCalledTimes(2)
      expect(s.state.output?.spectrogramError).toBe('Retry failed: boom')
      expect(s.state.retryingFor).toBeNull()
      await s.retrySpectrogram() // failing again keeps the prefix, without stacking it
      expect(s.state.output?.spectrogramError).toBe('Retry failed: boom')
    })

    it('runs one request at a time', async () => {
      const pending = deferred<Answer>()
      let n = 0
      const analyze = vi.fn(() => (++n === 1 ? Promise.reject(new ApiError('boom', 500)) : pending.promise))
      const s = await failed(analyze)
      const first = s.retrySpectrogram()
      expect(s.state.retryingFor).toBe(s.state.output)
      expect(s.state.output?.spectrogramError).toBe('boom') // stays until the retry settles
      await s.retrySpectrogram() // ignored
      expect(analyze).toHaveBeenCalledTimes(2)
      pending.resolve(answer(ID))
      await first
      expect(s.state.output?.spectrogram).toEqual(SPEC)
      expect(s.state.output?.spectrogramError).toBeNull()
    })

    it('does nothing without an error or without an output', async () => {
      const analyze = vi.fn(async () => answer(ID))
      const s = createStudio(fakeApi({ analyze }), { pollIntervalMs: 0 })
      await s.retrySpectrogram()
      await s.loadJob(withMix(ID), false)
      await s.retrySpectrogram()
      expect(analyze).toHaveBeenCalledTimes(1)
    })

    it('drops the answer when another output replaced the one being retried', async () => {
      const pending = deferred<Answer>()
      let n = 0
      const analyze = vi.fn((id: string) => {
        if (id !== ID) return Promise.resolve(answer(id))
        return ++n === 1 ? Promise.reject(new ApiError('boom', 500)) : pending.promise
      })
      const s = await failed(analyze)
      const retrying = s.retrySpectrogram()
      await s.loadJob(withMix('c'.repeat(32)), false)
      pending.reject(superseded())
      await retrying
      expect(s.state.output?.jobId).toBe('c'.repeat(32))
      expect(s.state.output?.spectrogramError).toBeNull()
      expect(s.state.output?.spectrogram).toEqual(SPEC)
    })

    it('retries the new output while the old output still has a retry in flight (#178)', async () => {
      const OTHER = 'c'.repeat(32)
      const oldPending = deferred<Answer>()
      const calls: Record<string, number> = {}
      const analyze = vi.fn((id: string) => {
        const n = (calls[id] = (calls[id] ?? 0) + 1)
        if (id === ID) return n === 1 ? Promise.reject(new ApiError('boom', 500)) : oldPending.promise
        return n === 1 ? Promise.reject(new ApiError('other boom', 500)) : Promise.resolve(answer(id))
      })
      const s = await failed(analyze)
      const oldOutput = s.state.output
      const oldRetry = s.retrySpectrogram()
      expect(s.state.retryingFor).toBe(oldOutput)
      await s.loadJob(withMix(OTHER), false) // replaced while the old retry is running
      expect(s.state.output?.spectrogramError).toBe('other boom')
      expect(s.state.retryingFor).not.toBe(s.state.output) // the old retry does not count for it
      await s.retrySpectrogram()
      expect(analyze).toHaveBeenLastCalledWith(OTHER)
      expect(s.state.output?.spectrogram).toEqual(SPEC)
      expect(s.state.output?.spectrogramError).toBeNull()
      oldPending.resolve(answer(ID))
      await oldRetry
      expect(s.state.retryingFor).toBeNull()
      expect(s.state.output?.jobId).toBe(OTHER)
    })

    it('ABA: A -> B -> A\' while the retry of A runs keeps A\' separate (#181)', async () => {
      const B = 'c'.repeat(32)
      const oldPending = deferred<Answer>()
      const newPending = deferred<Answer>()
      let aCalls = 0
      const analyze = vi.fn((id: string) => {
        if (id === B) return Promise.resolve(answer(id))
        const n = ++aCalls
        if (n === 1 || n === 3) return Promise.reject(new ApiError('boom', 500)) // A and A' first tries
        return n === 2 ? oldPending.promise : newPending.promise // A's retry, then A''s retry
      })
      const s = await failed(analyze)
      const outputA = s.state.output
      const retryA = s.retrySpectrogram()
      expect(s.state.retryingFor).toBe(outputA)
      await s.loadJob(withMix(B), false)
      await s.loadJob(withMix(ID), false) // A': same job id, a new output that failed again
      const outputA2 = s.state.output
      expect(outputA2).not.toBe(outputA)
      expect(outputA2?.spectrogramError).toBe('boom')
      expect(s.state.retryingFor).not.toBe(outputA2) // A's retry does not count for A'
      const retryA2 = s.retrySpectrogram()
      expect(s.state.retryingFor).toBe(outputA2)
      oldPending.resolve(answer(ID)) // the stale answer of A must not land on A'
      await retryA
      expect(s.state.output?.spectrogram).toBeNull()
      expect(s.state.retryingFor).toBe(outputA2) // nor clear A''s own retry
      newPending.resolve(answer(ID))
      await retryA2
      expect(s.state.output?.spectrogram).toEqual(SPEC)
      expect(s.state.output?.spectrogramError).toBeNull()
      expect(s.state.retryingFor).toBeNull()
    })
  })
})
