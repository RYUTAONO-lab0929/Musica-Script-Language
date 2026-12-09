/**
 * Types for the local MusicaScript API (src/musicascript/api) and the Music IR it serves.
 * Only fields the UI reads are typed; the backend may send more.
 */

export type Severity = 'error' | 'warning' | 'info'

export interface Diagnostic {
  code: string
  severity: Severity | string
  message: string
  /** 1-based; 0 when the diagnostic has no location */
  line: number
  /** 1-based; 0 when unknown */
  column: number
  hint: string | null
}

export interface CheckResponse {
  ok: boolean
  diagnostics: Diagnostic[]
}

export type JobKind = 'render' | 'compose'
export type JobStatus
  = | 'queued'
    | 'running'
    | 'completed'
    | 'failed'
    | 'cancelled'
    | 'timed_out'
    | 'interrupted'
    | 'expired'

export const FINAL_STATUSES: readonly JobStatus[] = [
  'completed',
  'failed',
  'cancelled',
  'timed_out',
  'interrupted',
  'expired',
]

export interface JobFiles {
  mix: string | null
  stems: Record<string, string>
  ir: string | null
  source: string | null
}

export interface JobError {
  type?: string
  message?: string
  diagnostics?: Diagnostic[]
}

export interface Job {
  id: string
  kind: JobKind
  status: JobStatus
  created_at: number
  started_at: number | null
  finished_at: number | null
  progress: { stage?: string, iteration?: number, max_iters?: number } | null
  provider: string | null
  iterations: number | null
  analysis_summary: Record<string, number | null> | null
  result: Record<string, unknown> | null
  error: JobError | null
  files: JobFiles | null
  url: string
}

export interface HistoryItem {
  id: string
  kind: JobKind
  status: JobStatus
  created_at: number
  provider: string | null
  iterations: number | null
  analysis_summary: Record<string, number | null> | null
  error: { type: string | null, message: string | null } | null
}

export interface HistoryResponse {
  total: number
  limit: number
  offset: number
  jobs: HistoryItem[]
}

export interface ProviderInfo {
  name: string
  available: boolean
  enabled: boolean
  is_ai: boolean
  paid_api: boolean
}

export interface Diagnostics {
  api_version: string
  versions: Record<string, string | null>
  providers: ProviderInfo[]
  default_provider: string
  runtimes?: { name: string, available: boolean }[]
  limits: {
    max_prompt_chars: number
    max_compose_iters: number
    sample_rates: number[]
    max_duration_s: number
    [k: string]: unknown
  }
}

export type SampleRate = 22050 | 44100 | 48000 | 96000

export interface ComposeRequest {
  prompt: string
  provider: string
  max_iters: number
  sample_rate: SampleRate
  /** a reference dossier in the server's local store (#157, #196): `dos-` + 16 hex digits */
  dossier?: string
}

// ---------------------------------------------------------------- reference dossiers (#196)

export interface DossierLicence {
  id: string
  non_commercial: boolean
  share_alike: boolean
  no_derivatives: boolean
  attribution_required?: boolean
}

export interface DossierSummary {
  id: string
  request: Record<string, string>
  items: number
  updated_at: string
  content_hash: string
  non_commercial: boolean
  share_alike: boolean
  /** absent from servers before #230 */
  no_derivatives?: boolean
  error?: string
}

export interface DossierList {
  /** dossier files in the store; more than `dossiers.length` when the list is truncated */
  total: number
  /** true when the server listed only part of the store (#230); absent from older servers */
  truncated?: boolean
  dossiers: DossierSummary[]
}

/** `dataset` (+ relative `path`), `url` (+ `retrieved_at`) or `user_file` */
export interface DossierCitation {
  dataset?: string
  path?: string
  url?: string
  retrieved_at?: string
  user_file?: string
}

export interface DossierItem {
  id: string
  kind: string
  title: string | null
  composer: string | null
  citation: DossierCitation
  licence: DossierLicence
}

export interface DossierDetail {
  id: string
  request: Record<string, string>
  content_hash: string
  updated_at: string
  items_total: number
  items: DossierItem[]
}

export interface Spectrogram {
  sample_rate: number
  frame_times_s: number[]
  band_edges_hz: number[]
  /** db[frame][band], dBFS, floored at db_floor */
  db: number[][]
  db_floor: number
  method: string
}

export interface AnalyzeResponse {
  job_id: string
  file: string
  analysis: Record<string, unknown> | null
  analysis_note: string | null
  spectrogram: Spectrogram
}

// ---------------------------------------------------------------- Music IR (0.4.0 subset)

export interface SourceRef {
  line: number
  beat: number | null
}

export interface NoteEvent {
  kind: 'note'
  start: number
  dur: number
  freq: number
  label?: string | null
  velocity?: number
  source?: SourceRef
}

export interface SynthEvent {
  kind: 'synth'
  start: number
  dur: number
  freq?: number | null
  velocity?: number
  source?: SourceRef
}

export interface AudioEvent {
  kind: 'audio'
  start: number
  dur: number
  asset: string
  velocity?: number
  source?: SourceRef
}

export type IrEvent = NoteEvent | SynthEvent | AudioEvent

export interface ControlCurve {
  target: string
  points: [number, number][]
  interp: 'linear' | 'exp' | 'step' | 'smooth'
  unit?: string | null
  device?: string | null
}

export interface IrTrack {
  id: string
  instrument: string
  bus?: string | null
  events: IrEvent[]
  controls?: ControlCurve[]
}

export interface IrBus {
  id: string
  controls?: ControlCurve[]
}

export interface MusicIR {
  schema_version: string
  title: string
  duration: number
  channels: number
  meter: unknown
  tempo: { start_time: number, bpm: number, bpm_end?: number }[]
  tuning: { kind: string, [k: string]: unknown }
  instruments: { id: string, kind: string }[]
  buses: IrBus[]
  tracks: IrTrack[]
}
