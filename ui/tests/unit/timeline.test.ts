import { describe, expect, it } from 'vitest'
import { buildTimeline, curveAt, sampleCurve, timeTicks } from '~/lib/timeline'
import type { ControlCurve, MusicIR } from '~/lib/types'

const IR: MusicIR = {
  schema_version: '0.4.0',
  title: 'T',
  duration: 16,
  channels: 2,
  meter: null,
  tempo: [{ start_time: 0, bpm: 72 }],
  tuning: { kind: 'edo' },
  instruments: [{ id: 'bass', kind: 'synth.subtractive' }, { id: 'grain', kind: 'synth.granular' }],
  buses: [{ id: 'space', controls: [{ target: 'mix', points: [[0, 0], [16, 0.7]], interp: 'smooth', device: 'space.0' }] }],
  tracks: [
    {
      id: 'line',
      instrument: 'bass',
      bus: 'space',
      events: [
        { kind: 'note', start: 0, dur: 4, freq: 55, label: 'A1', source: { line: 22, beat: 0 } },
        { kind: 'note', start: 4, dur: 4, freq: 110, label: 'A2', source: { line: 22, beat: 4.8 } },
      ],
      controls: [{ target: 'cutoff', points: [[0, 150], [4, 2000]], interp: 'exp', unit: 'Hz' }],
    },
    {
      id: 'tex',
      instrument: 'grain',
      events: [
        { kind: 'synth', start: 1, dur: 20, freq: null },
        { kind: 'audio', start: 2, dur: 1, asset: 'smp_0123' },
      ],
    },
  ],
}

describe('curveAt (mirrors runtime/standalone/renderer.curve_at_times)', () => {
  const c = (interp: ControlCurve['interp']): ControlCurve => ({ target: 'x', points: [[0, 100], [10, 1000]], interp })
  it('holds the ends', () => {
    expect(curveAt(c('linear'), -1)).toBe(100)
    expect(curveAt(c('linear'), 11)).toBe(1000)
  })
  it('interpolates per mode', () => {
    expect(curveAt(c('linear'), 5)).toBeCloseTo(550)
    expect(curveAt(c('exp'), 5)).toBeCloseTo(Math.sqrt(100 * 1000))
    expect(curveAt(c('step'), 9.9)).toBe(100)
    expect(curveAt(c('smooth'), 5)).toBeCloseTo(550)
    expect(curveAt(c('smooth'), 2.5)).toBeCloseTo(100 + 900 * (0.0625 * (3 - 0.5)))
  })
  it('falls back to linear when exp has non-positive values', () => {
    expect(curveAt({ target: 'g', points: [[0, -10], [10, 10]], interp: 'exp' }, 5)).toBeCloseTo(0)
  })
})

describe('sampleCurve', () => {
  it('extends flat to the piece end and draws steps with vertical edges', () => {
    const pts = sampleCurve({ target: 'x', points: [[1, 0], [2, 1]], interp: 'step' }, 4)
    expect(pts).toEqual([[0, 0], [1, 0], [2, 0], [2, 1], [4, 1]])
  })
})

describe('buildTimeline', () => {
  const m = buildTimeline(IR)
  it('lays out tracks, track curves and bus curves as lanes', () => {
    expect(m.lanes.map(l => `${l.kind}:${l.id}`)).toEqual([
      'events:line',
      'curve:line:cutoff:0',
      'events:tex',
      'curve:bus space:space.0.mix:0',
    ])
    expect(m.counts).toEqual({ note: 2, synth: 1, audio: 1, curves: 2 })
  })
  it('uses the latest event end as duration', () => {
    expect(m.duration).toBe(21)
  })
  it('places notes on a per-track log-frequency axis and keeps source lines', () => {
    const lane = m.lanes[0]!
    if (lane.kind !== 'events') throw new Error('expected events')
    expect(lane.events.map(e => e.y)).toEqual([0, 1])
    expect(lane.events[0]!.line).toBe(22)
    expect(lane.events[0]!.label).toBe('A1')
  })
  it('does not invent pitch for unpitched events', () => {
    const lane = m.lanes[2]!
    if (lane.kind !== 'events') throw new Error('expected events')
    expect(lane.events.map(e => [e.kind, e.y, e.label])).toEqual([['synth', null, 'synth'], ['audio', null, 'smp_0123']])
  })
  it('normalises Hz curves on a log scale', () => {
    const lane = m.lanes[1]!
    if (lane.kind !== 'curve') throw new Error('expected curve')
    expect(lane.logScale).toBe(true)
    expect(lane.min).toBe(150)
    expect(lane.max).toBe(2000)
    for (const [, v] of lane.points) expect(v).toBeGreaterThanOrEqual(0)
  })
})

describe('timeTicks', () => {
  it('picks round steps', () => {
    expect(timeTicks(12, 6)).toEqual([0, 2, 4, 6, 8, 10, 12])
    expect(timeTicks(0)).toEqual([0])
  })
})
