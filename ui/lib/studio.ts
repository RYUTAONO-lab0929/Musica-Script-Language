/**
 * Studio state and actions, independent of Nuxt so it can be unit-tested with a fake API.
 * Components receive it through provide/inject (see app.vue and composables/useStudio.ts).
 */
import { markRaw, reactive } from 'vue'
import { analyzeShown, ApiError, isFinal, pollJob, type Api } from './api'
import { isDossierId } from './dossier'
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
      /** optional reference dossier id (#196); '' = none */
      dossier: '',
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
    /** True while openHistoryItem() fetches a job and swaps its source into the editor. Compose,
     *  render and further opens are refused meanwhile, so the editor and the output panel always
     *  show the same job (#134, #149). It ends with the source swap: the job's IR and spectrogram
     *  may still be loading, and a later job simply replaces that output (#149). */
    opening: false,
    /** The output whose spectrogram retrySpectrogram() is fetching again, or null. Tracked per
     *  output: a retry still running for an output that was replaced must not block the new one
     *  (#178). Compare it with `output` to know whether the shown output is being retried. */
    retryingFor: null as LoadedOutput | null,
  })

  let checkTimer: ReturnType<typeof setTimeout> | null = null
  let checkSeq = 0
  let pollAbort: AbortController | null = null
  /** The editor text as last loaded from (or submitted to) the backend: anything else is unsaved. */
  let savedSource = state.source
  /** The text `state.diagnostics` / `state.checkError` describe (null: none checked yet). */
  let checkedSource: string | null = null
  /** True from the start of render() until its pre-render check is done (#134). */
  let renderStarting = false

  /** Put a job's source in the editor. `guard` is the editor text the user agreed to replace
   *  when opening a history item (null: replace unconditionally); if the user typed while the
   *  job's files were fetched, the source is not replaced. Each call passes its own guard, so one
   *  load cannot clear another's (#134). */
  function loadSource(src: string, guard: string | null): boolean {
    if (guard !== null && state.source !== guard) {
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
    if (state.opening) {
      // its output could otherwise be replaced by the opened job's source, or keep it from loading
      state.notice = 'wait for the opened job to finish loading before composing'
      return Promise.resolve()
    }
    const { dossier, ...rest } = state.compose
    const req: ComposeRequest = { ...rest, prompt: state.compose.prompt.trim() }
    const id = dossier.trim()
    if (id) {
      if (!isDossierId(id)) {
        state.jobError = 'the dossier id must be dos- followed by 16 lowercase hex digits'
        return Promise.resolve()
      }
      req.dossier = id
    }
    return run(() => api.compose(req), true)
  }

  /** Diagnostics for exactly `src`: the shown ones when they are current (checked text, no
   *  pending debounce, no check running, and that check succeeded), otherwise a fresh /check of
   *  `src`. A failed check is always retried, so rendering works again once the backend recovers
   *  (#134). Its result is shown too when the editor still holds `src`. Throws when /check fails. */
  async function diagnosticsFor(src: string): Promise<Diagnostic[]> {
    if (checkedSource === src && checkTimer === null && !state.checking && state.checkError === null) {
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
   *  it is refused when it has errors or cannot be checked. Refused while a history item loads,
   *  and skipped when a job replaced the editor text during the check (#134). */
  async function render() {
    if (state.busy || renderStarting) return
    if (state.opening) {
      state.notice = 'wait for the opened job to finish loading before rendering'
      return
    }
    renderStarting = true
    const src = state.source
    const savedBefore = savedSource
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
    if (state.source !== src && savedSource !== savedBefore) {
      // a compose started and finished while checking and put its piece in the editor:
      // rendering the older text now would replace the compose output
      state.notice = 'a finished job replaced the editor text while checking: not rendering the older text'
      return
    }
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

  /** Show a finished job: audio, IR timeline, spectrogram; optionally its source in the editor
   *  (`guard`: see loadSource). */
  async function loadJob(job: Job, replaceSource: boolean, guard: string | null = null) {
    const { swap, rest } = startLoad(job, replaceSource, guard)
    await Promise.all([swap, rest])
  }

  interface LoadParts {
    /** Settles once the job's source is in the editor (or was kept out of it). Rejects when the
     *  source cannot be fetched. */
    swap: Promise<unknown>
    /** Everything else (IR, spectrogram, re-check of the loaded source); never rejects. */
    rest: Promise<unknown>
  }

  /** Start loading a job (see loadJob). The output panel is updated synchronously. */
  function startLoad(job: Job, replaceSource: boolean, guard: string | null): LoadParts {
    const done: LoadParts = { swap: Promise.resolve(), rest: Promise.resolve() }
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
        if (loadSource(last, guard)) void check()
      }
      return done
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
        if (loadSource(last, guard)) void check()
      }
      return done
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
    let swap: Promise<unknown> = Promise.resolve()
    if (replaceSource && files?.source) {
      const swapped = api.text(files.source).then(src => loadSource(src, guard))
      swap = swapped
      // a fetch failure is reported through `swap`
      tasks.push(swapped.then(loaded => (loaded ? check() : undefined), () => undefined))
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
      tasks.push(fetchSpectrogram(shown))
    }
    return { swap, rest: Promise.all(tasks) }
  }

  /** Fetch the spectrogram of `shown` (a reactive output) and store it, or the error, on it.
   *  Another view's /analyze can supersede this one: it is retried while `shown` is still the
   *  output on screen (#170). `errorPrefix` goes in front of a failure message. Never rejects. */
  function fetchSpectrogram(shown: LoadedOutput, errorPrefix = ''): Promise<void> {
    return analyzeShown(() => api.analyze(shown.jobId), () => state.output === shown).then(
      (a) => {
        if (!a) return
        shown.spectrogram = markRaw(a.spectrogram)
        shown.spectrogramError = null
      },
      (e) => { shown.spectrogramError = `${errorPrefix}${message(e)}` },
    )
  }

  /** Run the spectrogram request again for the output that is shown now (#174). Does nothing
   *  unless that request failed, or while a retry for this very output is running. The old error
   *  stays on screen until the request settles (the panel keeps its Retry button, disabled, so
   *  keyboard focus is not lost); the result then replaces it. If the output is replaced
   *  meanwhile, the answer is dropped (analyzeShown) and the new output can be retried at once
   *  (#178). A retry that fails reports "Retry failed: <message>", so the text differs from the
   *  first failure even when the message is the same (#181). */
  async function retrySpectrogram() {
    const shown = state.output
    if (!shown?.mixUrl || !shown.spectrogramError || state.retryingFor === shown) return
    state.retryingFor = shown
    try {
      await fetchSpectrogram(shown, 'Retry failed: ')
    }
    finally {
      if (state.retryingFor === shown) state.retryingFor = null
    }
  }

  /** Show a past job and put its source in the editor. Refused while a job runs (its result
   *  would overwrite the opened one), while a render is being checked, and while another history
   *  item loads (#134); asks before discarding unsaved editor changes. */
  async function openHistoryItem(id: string) {
    if (state.busy) {
      state.notice = 'wait for the running job to finish (or cancel it) before opening another'
      return
    }
    if (renderStarting) {
      state.notice = 'a render is starting: open the job when it has been submitted'
      return
    }
    if (state.opening) {
      state.notice = 'another job is still opening'
      return
    }
    state.opening = true
    let released = false
    const release = () => {
      if (!released) {
        released = true
        state.opening = false
      }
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
      const { swap, rest } = startLoad(job, true, state.source)
      await swap
      release() // the editor and the output panel now show this job (#149)
      await rest
    }
    catch (e) {
      state.jobError = message(e)
    }
    finally {
      release()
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
    retrySpectrogram,
    hasUnsavedSource,
    refreshHistory,
    revealLine,
    dispose,
  }
}

/** Warnings the renderer reported for a job (`result.render.warnings`, #149), as display text.
 *  Read generically: a string is shown as is, an object by its `message` (else as JSON), so
 *  warnings the renderer adds later appear without UI changes. */
export function renderWarnings(job: Job | null | undefined): string[] {
  const render = job?.result?.render
  if (!render || typeof render !== 'object') return []
  const list = (render as Record<string, unknown>).warnings
  if (!Array.isArray(list)) return []
  const out: string[] = []
  for (const w of list) {
    if (typeof w === 'string') {
      if (w.trim()) out.push(w)
      continue
    }
    if (w === null || w === undefined) continue
    const msg = typeof w === 'object' ? (w as Record<string, unknown>).message : undefined
    out.push(typeof msg === 'string' && msg.trim() ? msg : JSON.stringify(w))
  }
  return out
}

export type Studio = ReturnType<typeof createStudio>
