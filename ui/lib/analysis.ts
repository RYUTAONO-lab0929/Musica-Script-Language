/**
 * Composition Analysis: turns what the backend measured (`musicascript.analysis.analyze` /
 * `evaluate` output, the render report and the compose loop's history) into labelled rows.
 * Unknown keys are shown under their own name rather than dropped or guessed at.
 */
import { formatValue } from './format'

const KNOWN: Record<string, [label: string, unit: string]> = {
  duration_s: ['Duration', 's'],
  sample_rate: ['Sample rate', 'Hz'],
  channels: ['Channels', ''],
  finite: ['All samples finite', ''],
  peak_dbfs: ['Peak', 'dBFS'],
  true_peak_dbfs: ['True peak', 'dBTP'],
  rms_dbfs: ['RMS', 'dBFS'],
  crest_factor_db: ['Crest factor', 'dB'],
  dynamic_range_db: ['Dynamic range', 'dB'],
  silence_ratio: ['Silence ratio', ''],
  spectral_centroid_hz: ['Spectral centroid', 'Hz'],
  spectral_flux: ['Spectral flux', ''],
  stereo_correlation: ['Stereo correlation', ''],
  onset_count: ['Onsets', ''],
  dominant_frequencies_hz: ['Dominant frequencies', 'Hz'],
  channel_rms_dbfs: ['RMS per channel', 'dBFS'],
  // render report
  engine: ['Engine', ''],
  pre_ceiling_peak_dbfs: ['Peak before ceiling', 'dBFS'],
  safety_gain_db: ['Safety gain', 'dB'],
  tracks: ['Tracks', ''],
  audio_events: ['Audio events', ''],
  speakers: ['Speaker layout', ''],
  render_seconds: ['Render time', 's'],
  midi_used: ['MIDI used', ''],
}

export function metricLabel(key: string): string {
  const k = key.split('.').pop() ?? key
  const known = KNOWN[k]
  if (known) return known[0]
  const s = k.replace(/_/g, ' ')
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export interface MetricRow {
  key: string
  label: string
  value: string
  unit: string
}

export interface MetricGroup {
  key: string
  label: string
  rows: MetricRow[]
}

/** Top-level scalars (and scalar lists) form the first group; each nested object becomes its
 *  own group with its scalar leaves, one level deep (deeper values are shown as JSON). */
export function metricGroups(data: Record<string, unknown> | null | undefined, title = 'Measurements'): MetricGroup[] {
  if (!data) return []
  const row = (key: string, v: unknown): MetricRow => ({
    key,
    label: metricLabel(key),
    value: formatValue(v),
    unit: KNOWN[key.split('.').pop() ?? key]?.[1] ?? '',
  })
  const isLeaf = (v: unknown) =>
    v === null || typeof v !== 'object' || (Array.isArray(v) && v.every(e => typeof e !== 'object' || e === null))
  const main: MetricGroup = { key: '', label: title, rows: [] }
  const nested: MetricGroup[] = []
  for (const [k, v] of Object.entries(data)) {
    if (isLeaf(v)) {
      main.rows.push(row(k, v))
    }
    else if (Array.isArray(v)) {
      main.rows.push(row(k, v))
    }
    else {
      const rows = Object.entries(v as Record<string, unknown>).map(([k2, v2]) => row(`${k}.${k2}`, v2))
      nested.push({ key: k, label: metricLabel(k), rows })
    }
  }
  return [main, ...nested].filter(g => g.rows.length > 0)
}

export interface ComposeStep {
  iteration: number
  outcome: 'rendered' | 'compile errors' | 'render error' | 'provider error'
  detail: string
  deficit: number | null
  stop: string | null
  seconds: number | null
}

/** One row per iteration of a compose job's revise loop (`result.history`). */
export function composeSteps(result: Record<string, unknown> | null | undefined): ComposeStep[] {
  const history = result?.history
  if (!Array.isArray(history)) return []
  return history.filter(h => h && typeof h === 'object').map((raw, i) => {
    const h = raw as Record<string, unknown>
    const iteration = typeof h.iteration === 'number' ? h.iteration : i + 1
    const base = { iteration, deficit: null, stop: null, seconds: null }
    if (typeof h.provider_error === 'string') return { ...base, outcome: 'provider error', detail: h.provider_error }
    if (Array.isArray(h.compile_errors)) {
      return { ...base, outcome: 'compile errors', detail: `${h.compile_errors.length} diagnostic(s)` }
    }
    if (typeof h.render_error === 'string') return { ...base, outcome: 'render error', detail: h.render_error }
    const problems = Array.isArray(h.audio_problems) ? (h.audio_problems as unknown[]).map(String) : []
    const deficit = (h.objective_deficit as { deficit?: unknown } | undefined)?.deficit
    const decision = h.stop_decision as { stop?: unknown, reason?: unknown } | undefined
    return {
      iteration,
      outcome: 'rendered',
      detail: problems.length ? problems.join('; ') : 'no audio problems found',
      deficit: typeof deficit === 'number' ? deficit : null,
      stop: decision?.stop ? String(decision.reason ?? 'stop') : null,
      seconds: typeof h.seconds === 'number' ? h.seconds : null,
    }
  })
}

/** WAV files of a finished job that `/analyze` accepts: the mix (file null) and each stem
 *  (`stems/<name>.wav`, taken from the job's own file URLs). */
export function analyzableFiles(job: { id: string, files: { mix: string | null, stems: Record<string, string> } | null }): { label: string, file: string | null }[] {
  if (!job.files?.mix) return []
  const prefix = `/jobs/${job.id}/files/`
  const stems = Object.entries(job.files.stems ?? {})
    .filter(([, url]) => url.startsWith(prefix) && url.endsWith('.wav'))
    .map(([name, url]) => ({ label: `stem ${name}`, file: url.slice(prefix.length) }))
  return [{ label: 'mix', file: null }, ...stems]
}
