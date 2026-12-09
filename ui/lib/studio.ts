/**
 * Studio state and actions, independent of Nuxt so it can be unit-tested with a fake API.
 * Components receive it through provide/inject (see app.vue and composables/useStudio.ts).
 */
import { markRaw, reactive } from 'vue'
import { ApiError, isFinal, pollJob, type Api } from './api'
import { hasErrors } from './editor'
import type {
  ComposeRequest,
  Diagnostic,
  Diagnostics,
  HistoryItem,
  Job,
  MusicIR,
  SampleRate,
  Spectrogram,
} from './types'

export const DEFAULT_SOURCE = `piece "Sketch" {
  meta { seed: 1 }
  tempo 72
  tuning edo(12, a4: 440hz)

  let motif = seq [D4:1b, F4:1b, A4:1b, G4:2b, rest:1b]
  instrument bell = synth.additive(partials: [1, 0.4, 0.2], decay: 2s, release: 800ms)
  bus space = fx.reverb(size: 0.75, mix: 0.3)

  part a on bell -> space {
    at 0b: motif vel 0.7
    at 6b: transpose(motif, 5st) vel 0.6
  }
}
`

export interface LoadedOutput {
  jobId: string
  kind: Job['kind']
  mixUrl: string | null
  stems: { name: string, url: string }[]
  summary: Record<string, number | null> | null
  ir: MusicIR | null
  irError: string | null
  spectrogram: Spectrogram | null
  spectrogramError: string | null
  /** compose only: true when the rule-based / AI loop met its audio checks */
  composeOk: boolean | null
  aiGenerated: boolean | null
}

export interface StudioOptions {
  pollIntervalMs?: number
  checkDelayMs?: number
  /** Asked before an action would discard unsaved editor changes; false keeps them.
   *  Default: `window.confirm` in a browser, otherwise always discard. */
  confirmDiscard?: (message: string) => boolean
}

function defaultConfirm(msg: string): boolean {
  return typeof window === 'undefined' || typeof window.confirm !== 'function' ? true : window.confirm(msg)
}

function message(e: unknown): string {
  if (e instanceof ApiError) return e.message
  if (e instanceof Error) return e.message
  return String(e)
}

export function createStudio(api: Api, opts: StudioOptions = {}) {
  const state = reactive({
    backend: null as Diagnostics | null,
    backendError: null as string | null,
    compose: {
      prompt: '',
      provider: 'rule-based',
      max_iters: 3,
      sample_rate: 48000 as SampleRate,
    } satisfies ComposeRequest,
    renderSampleRate: 48000 as SampleRate,
    source: DEFAULT_SOURCE,
    diagnostics: [] as Diagnostic[],
    checking: false,
    checkError: null as string | null,
    job: null as Job | null,
    jobError: null as string | null,
    busy: false,
    output: null as LoadedOutput | null,
    history: [] as HistoryItem[],
    historyError: null as string | null,
    playhead: 0,
    reveal: null as { line: number, column: number, nonce: number } | null,
    notice: null as string | null,
  })

  let checkTimer: ReturnType<typeof setTimeout> | null = null
  let checkSeq = 0
  let pollAbort: AbortController | null = null
  /** The editor text as last loaded from (or submitted to) the backend: anything else is unsaved. */
  let savedSource = state.source
  /** The text `state.diagnostics` / `state.checkError` describe (null: none checked yet). */
  let checkedSource: string | null = null
  let renderStarting = false
  /** Set while a history item loads: the editor text the user agreed to replace. If the user
   *  types while the job's files are fetched, the source is not replaced. */
  let replaceGuard: string | null = null

  /** Put a job's source in the editor (unless the user edited it while it was loading). */
  function loadSource(src: string): boolean {
    if (replaceGuard !== null && state.source !== replaceGuard) {
      state.notice = 'the editor changed while the job was loading: kept your edits'
      return false
    }
    state.source = src
    savedSource = src
    return true
  }

  /** True when the editor holds text that no job on the backend has a copy of. */
  function hasUnsavedSource(): boolean {
    return state.source !== savedSource
  }

  async function init() {
    try {
      state.backend = await api.diagnostics()
      state.backendError = null
      state.compose.provider = state.backend.default_provider
    }
    catch (e) {
      state.backendError = message(e)
      return
    }
    void refreshHistory()
    void check()
  }

  async function refreshHistory() {
    try {
      state.history = (await api.history(20)).jobs
      state.historyError = null
    }
    catch (e) {
      state.historyError = message(e)
    }
  }

  async function check() {
    const seq = ++checkSeq
    const src = state.source
    state.checking = true
    try {
      const res = await api.check(src)
      if (seq === checkSeq) {
        state.diagnostics = res.diagnostics
        state.checkError = null
        checkedSource = src
      }
    }
    catch (e) {
      if (seq === checkSeq) {
        state.checkError = message(e)
        checkedSource = src
      }
    }
    finally {
      if (seq === checkSeq) state.checking = false
    }
  }

  function setSource(src: string) {
    state.source = src
    if (checkTimer) clearTimeout(checkTimer)
    checkTimer = setTimeout(() => {
      checkTimer = null
      void check()
    }, opts.checkDelayMs ?? 300)
  }

  async function format() {
    try {
      const res = await api.format(state.source)
      if (res.changed) state.source = res.source // a formatted edit is still unsaved
      await check()
    }
    catch (e) {
      state.checkError = message(e)
    }
  }

  function revealLine(line: number, column = 1) {
    state.reveal = { line, column, nonce: (state.reveal?.nonce ?? 0) + 1 }
  }

  async function run(submit: () => Promise<Job>, replaceSource: boolean) {
    pollAbort?.abort()
    const abort = new AbortController()
    pollAbort = abort
    state.busy = true
    state.jobError = null
    state.notice = null
    try {
      state.job = await submit()
      const job = await pollJob(api, state.job.id, {
        intervalMs: opts.pollIntervalMs ?? 500,
        signal: abort.signal,
        onUpdate: (j) => {
          if (!abort.signal.aborted) state.job = j
        },
      })
      if (abort.signal.aborted) return
      await loadJob(job, replaceSource)
    }
    catch (e) {
      if (!abort.signal.aborted) state.jobError = message(e)
    }
    finally {
      if (pollAbort === abort) {
        state.busy = false
        pollAbort = null
      }
      void refreshHistory()
    }
  }

  function compose() {
    const req: ComposeRequest = { ...state.compose, prompt: state.compose.prompt.trim() }
    return run(() => api.compose(req), true)
  }

  /** Diagnostics for exactly `src`: the shown ones when they are current (checked text, no
   *  pending debounce, no check running), otherwise a fresh /check of `src`. Its result is
   *  shown too when the editor still holds `src`. Throws when /check fails. */
  async function diagnosticsFor(src: string): Promise<Diagnostic[]> {
    if (checkedSource === src && checkTimer === null && !state.checking) {
      if (state.checkError) throw new Error(state.checkError)
      return state.diagnostics
    }
    let res: { diagnostics: Diagnostic[] }
    try {
      res = await api.check(src)
    }
    catch (e) {
      if (state.source === src) {
        checkSeq++ // supersede any older in-flight check
        state.checking = false
        state.checkError = message(e)
        checkedSource = src
      }
      throw e
    }
    if (state.source === src) {
      checkSeq++
      if (checkTimer) {
        clearTimeout(checkTimer)
        checkTimer = null
      }
      state.checking = false
      state.diagnostics = res.diagnostics
      state.checkError = null
      checkedSource = src
    }
    return res.diagnostics
  }

  /** Render the editor text. The diagnostics shown may lag behind typing (debounce or an
   *  in-flight /check), so the exact text is checked first and only that text is submitted;
   *  it is refused when it has errors or cannot be checked. */
  async function render() {
    if (state.busy || renderStarting) return
    renderStarting = true
    const src = state.source
    let diags: Diagnostic[]
    try {
      diags = await diagnosticsFor(src)
    }
    catch (e) {
      state.notice = `cannot check the source, not rendering: ${message(e)}`
      return
    }
    finally {
      renderStarting = false
    }
    if (hasErrors(diags)) {
      state.notice = 'fix the errors in the editor before rendering'
      return
    }
    if (state.busy) return // a compose started while checking: do not abort it
    return run(async () => {
      const job = await api.render(src, state.renderSampleRate)
      savedSource = src // the job keeps a copy (piece.msc) that history can reopen
      return job
    }, false)
  }

  async function cancel() {
    if (!state.job || isFinal(state.job)) return
    try {
      state.job = await api.cancel(state.job.id)
    }
    catch (e) {
      state.jobError = message(e)
    }
  }

  /** Show a finished job: audio, IR timeline, spectrogram; optionally its source in the editor. */
  async function loadJob(job: Job, replaceSource: boolean) {
    state.job = job
    if (job.status !== 'completed') {
      const err = job.error
      state.jobError = `${job.kind} job ${job.status}${err?.message ? `: ${err.message}` : ''}`
      if (err?.diagnostics?.length) {
        state.diagnostics = err.diagnostics
        checkedSource = null // they describe the job's source: re-check before trusting them
      }
      const last = job.result?.last_source
      if (replaceSource && typeof last === 'string' && last) {
        if (loadSource(last)) void check()
      }
      return
    }
    const files = job.files
    const result = job.result ?? {}
    const out: LoadedOutput = {
      jobId: job.id,
      kind: job.kind,
      mixUrl: files?.mix ? api.url(files.mix) : null,
      stems: Object.entries(files?.stems ?? {}).map(([name, url]) => ({ name, url: api.url(url) })),
      summary: job.analysis_summary,
      ir: null,
      irError: null,
      spectrogram: null,
      spectrogramError: null,
      composeOk: job.kind === 'compose' ? Boolean(result.ok) : null,
      aiGenerated: job.kind === 'compose' ? Boolean(result.ai_generated) : null,
    }
    if (job.kind === 'compose' && !files?.mix) {
      state.jobError = 'compose finished without a rendered piece'
      const last = result.last_source
      if (replaceSource && typeof last === 'string' && last) {
        if (loadSource(last)) void check()
      }
      return
    }
    state.output = out
    state.playhead = 0
    // re-render at the rate of what is being heard unless the user picks another one
    const sr = job.analysis_summary?.sample_rate
    if (typeof sr === 'number' && (state.backend?.limits.sample_rates ?? []).includes(sr)) {
      state.renderSampleRate = sr as SampleRate
    }
    const shown = state.output as LoadedOutput // the reactive proxy: writes below must go through it
    const tasks: Promise<unknown>[] = []
    if (replaceSource && files?.source) {
      tasks.push(
        api.text(files.source).then((src) => {
          if (loadSource(src)) return check()
        }),
      )
    }
    if (files?.ir) {
      tasks.push(
        api.ir(files.ir).then(
          (ir) => { shown.ir = markRaw(ir) },
          (e) => { shown.irError = message(e) },
        ),
      )
    }
    else {
      shown.irError = 'this job has no Music IR file'
    }
    if (files?.mix) {
      tasks.push(
        api.analyze(job.id).then(
          (a) => { shown.spectrogram = markRaw(a.spectrogram) },
          (e) => { shown.spectrogramError = message(e) },
        ),
      )
    }
    await Promise.all(tasks)
  }

  /** Show a past job and put its source in the editor. Refused while a job runs (its result
   *  would overwrite the opened one); asks before discarding unsaved editor changes. */
  async function openHistoryItem(id: string) {
    if (state.busy) {
      state.notice = 'wait for the running job to finish (or cancel it) before opening another'
      return
    }
    try {
      const job = await api.job(id)
      if (!isFinal(job)) {
        state.notice = `job ${id.slice(0, 8)} is still ${job.status}`
        return
      }
      if (state.busy) return // a compose/render started while fetching: its result wins
      if (jobHasSource(job) && hasUnsavedSource() && !(opts.confirmDiscard ?? defaultConfirm)(
        'The editor has unsaved changes. Replace them with the source of this job?',
      )) {
        return
      }
      state.jobError = null
      state.notice = null
      replaceGuard = state.source
      try {
        await loadJob(job, true)
      }
      finally {
        replaceGuard = null
      }
    }
    catch (e) {
      state.jobError = message(e)
    }
  }

  /** Whether loading `job` with replaceSource would put a source in the editor. */
  function jobHasSource(job: Job): boolean {
    if (job.status === 'completed' && job.files?.source) return true
    const last = job.result?.last_source
    return typeof last === 'string' && last !== ''
  }

  function dispose() {
    pollAbort?.abort()
    if (checkTimer) clearTimeout(checkTimer)
  }

  return {
    state,
    init,
    check,
    setSource,
    format,
    compose,
    render,
    cancel,
    loadJob,
    openHistoryItem,
    hasUnsavedSource,
    refreshHistory,
    revealLine,
    dispose,
  }
}

export type Studio = ReturnType<typeof createStudio>
