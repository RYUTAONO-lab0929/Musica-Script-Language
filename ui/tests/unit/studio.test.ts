import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import EditorPanel from '~/components/EditorPanel.vue'
import { STUDIO_KEY } from '~/composables/useStudio'
import { createApi, type Api } from '~/lib/api'
import { createStudio } from '~/lib/studio'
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
