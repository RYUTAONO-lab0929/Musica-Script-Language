/**
 * Timeline layout for a Music IR document. Pure functions, no DOM.
 *
 * The timeline is time-based (seconds), not MIDI-based: notes are placed by frequency on a
 * log axis local to each track, synth gestures and audio events by time only, and control
 * curves are drawn as continuous signals with the same interpolation as the standalone
 * renderer (`runtime/standalone/renderer.py: curve_at_times`).
 */
import type { ControlCurve, IrEvent, MusicIR } from './types'

export interface EventBox {
  kind: IrEvent['kind']
  start: number
  dur: number
  /** 0 (bottom) .. 1 (top) position inside the lane; null for unpitched events */
  y: number | null
  label: string
  line: number | null
}

export interface CurveLane {
  kind: 'curve'
  id: string
  owner: string
  target: string
  unit: string | null
  interp: ControlCurve['interp']
  min: number
  max: number
  logScale: boolean
  /** [time s, normalised 0..1] */
  points: [number, number][]
}

export interface EventLane {
  kind: 'events'
  id: string
  instrument: string
  bus: string | null
  events: EventBox[]
  freqMin: number | null
  freqMax: number | null
}

export type Lane = EventLane | CurveLane

export interface TimelineModel {
  title: string
  duration: number
  lanes: Lane[]
  counts: { note: number, synth: number, audio: number, curves: number }
}

/** Value of a control curve at time t; mirrors the standalone renderer. */
export function curveAt(c: ControlCurve, t: number): number {
  const ts = c.points.map(p => p[0])
  const vs = c.points.map(p => p[1])
  const n = ts.length
  if (n === 0) return Number.NaN
  if (n === 1 || t <= ts[0]!) return vs[0]!
  if (t >= ts[n - 1]!) return vs[n - 1]!
  let i = 0
  while (i < n - 2 && t >= ts[i + 1]!) i++
  const t0 = ts[i]!, t1 = ts[i + 1]!, v0 = vs[i]!, v1 = vs[i + 1]!
  if (c.interp === 'step') return v0
  let u = (t - t0) / Math.max(t1 - t0, 1e-12)
  if (c.interp === 'exp' && vs.every(v => v > 0)) {
    return Math.exp(Math.log(v0) + (Math.log(v1) - Math.log(v0)) * u)
  }
  if (c.interp === 'smooth') u = u * u * (3 - 2 * u)
  return v0 + (v1 - v0) * u
}

/** Sample a curve for drawing: every breakpoint plus `perSegment` points between them
 *  (steps get a vertical edge), extended flat to `duration`. */
export function sampleCurve(c: ControlCurve, duration: number, perSegment = 24): [number, number][] {
  const pts = [...c.points].sort((a, b) => a[0] - b[0])
  if (pts.length === 0) return []
  const out: [number, number][] = []
  if (pts[0]![0] > 0) out.push([0, pts[0]![1]])
  for (let i = 0; i < pts.length; i++) {
    const [t, v] = pts[i]!
    if (c.interp === 'step' && i > 0) out.push([t, pts[i - 1]![1]])
    out.push([t, v])
    const next = pts[i + 1]
    if (next && c.interp !== 'step' && c.interp !== 'linear') {
      for (let k = 1; k < perSegment; k++) {
        const tk = t + ((next[0] - t) * k) / perSegment
        out.push([tk, curveAt(c, tk)])
      }
    }
  }
  const last = pts[pts.length - 1]!
  if (last[0] < duration) out.push([duration, last[1]])
  return out
}

function normaliser(values: number[], log: boolean): { min: number, max: number, norm: (v: number) => number } {
  const min = Math.min(...values)
  const max = Math.max(...values)
  if (!(max > min)) return { min, max, norm: () => 0.5 }
  if (log) {
    const lo = Math.log(min), hi = Math.log(max)
    return { min, max, norm: v => (Math.log(v) - lo) / (hi - lo) }
  }
  return { min, max, norm: v => (v - min) / (max - min) }
}

function curveLane(owner: string, c: ControlCurve, duration: number, idx: number): CurveLane {
  const raw = sampleCurve(c, duration)
  const values = raw.map(p => p[1])
  const unit = c.unit ?? null
  const logScale = (unit === 'Hz' || c.interp === 'exp') && values.length > 0 && values.every(v => v > 0)
  const { min, max, norm } = normaliser(values, logScale)
  const device = c.device ? `${c.device}.` : ''
  return {
    kind: 'curve',
    id: `${owner}:${device}${c.target}:${idx}`,
    owner,
    target: `${device}${c.target}`,
    unit,
    interp: c.interp,
    min,
    max,
    logScale,
    points: raw.map(([t, v]) => [t, norm(v)]),
  }
}

export function eventLabel(e: IrEvent): string {
  if (e.kind === 'note') return e.label || `${e.freq.toFixed(1)} Hz`
  if (e.kind === 'audio') return e.asset
  return e.freq ? `synth ${e.freq.toFixed(1)} Hz` : 'synth'
}

export function buildTimeline(ir: MusicIR): TimelineModel {
  const lanes: Lane[] = []
  const counts = { note: 0, synth: 0, audio: 0, curves: 0 }
  let end = ir.duration || 0
  for (const track of ir.tracks) for (const e of track.events) end = Math.max(end, e.start + e.dur)
  for (const track of ir.tracks) {
    const freqs = track.events
      .map(e => (e.kind === 'audio' ? null : e.freq ?? null))
      .filter((f): f is number => typeof f === 'number' && f > 0)
    const { min, max, norm } = normaliser(freqs.length ? freqs : [1], true)
    const events: EventBox[] = track.events.map((e) => {
      counts[e.kind]++
      const f = e.kind === 'audio' ? null : e.freq ?? null
      return {
        kind: e.kind,
        start: e.start,
        dur: e.dur,
        y: f ? norm(f) : null,
        label: eventLabel(e),
        line: e.source && e.source.line > 0 ? e.source.line : null,
      }
    })
    lanes.push({
      kind: 'events',
      id: track.id,
      instrument: track.instrument,
      bus: track.bus ?? null,
      events,
      freqMin: freqs.length ? min : null,
      freqMax: freqs.length ? max : null,
    })
    ;(track.controls ?? []).forEach((c, i) => {
      counts.curves++
      lanes.push(curveLane(track.id, c, end, i))
    })
  }
  for (const bus of ir.buses ?? []) {
    ;(bus.controls ?? []).forEach((c, i) => {
      counts.curves++
      lanes.push(curveLane(`bus ${bus.id}`, c, end, i))
    })
  }
  return { title: ir.title, duration: end, lanes, counts }
}

/** Evenly spaced "nice" tick times for an axis of `duration` seconds. */
export function timeTicks(duration: number, maxTicks = 10): number[] {
  if (!(duration > 0)) return [0]
  const raw = duration / maxTicks
  const mag = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= raw) ?? raw
  const ticks: number[] = []
  for (let t = 0; t <= duration + 1e-9; t += step) ticks.push(Number(t.toFixed(6)))
  return ticks
}
