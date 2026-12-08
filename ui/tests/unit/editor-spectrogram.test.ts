import { describe, expect, it } from 'vitest'
import { hasErrors, markersByLine, offsetOf, positionOf, sortDiagnostics } from '~/lib/editor'
import { colourFor, frequencyTicks, spectrogramPixels } from '~/lib/spectrogram'
import type { Diagnostic } from '~/lib/types'

const d = (line: number, column: number, severity: string): Diagnostic => ({
  code: 'MS100',
  severity,
  message: 'm',
  line,
  column,
  hint: null,
})

describe('editor positions (1-based, like the compiler)', () => {
  const text = 'ab\ncde\n\nf'
  it('round-trips offsets', () => {
    for (let off = 0; off <= text.length; off++) {
      const p = positionOf(text, off)
      expect(offsetOf(text, p.line, p.column)).toBe(off)
    }
  })
  it('clamps beyond the line or text', () => {
    expect(offsetOf(text, 2, 99)).toBe(6)
    expect(offsetOf(text, 99, 1)).toBe(text.length)
    expect(offsetOf(text, 2, 0)).toBe(3)
  })
})

describe('diagnostic markers', () => {
  it('keeps the most severe diagnostic per line and ignores unlocated ones', () => {
    const m = markersByLine([d(3, 1, 'warning'), d(3, 5, 'error'), d(4, 1, 'warning'), d(0, 0, 'error')])
    expect([...m.entries()]).toEqual([[3, 'error'], [4, 'warning']])
  })
  it('sorts by position with unlocated last', () => {
    expect(sortDiagnostics([d(0, 0, 'error'), d(5, 2, 'error'), d(5, 1, 'warning')]).map(x => `${x.line}:${x.column}`))
      .toEqual(['5:1', '5:2', '0:0'])
  })
  it('detects errors', () => {
    expect(hasErrors([d(1, 1, 'warning')])).toBe(false)
    expect(hasErrors([d(1, 1, 'error')])).toBe(true)
  })
})

describe('spectrogram rendering', () => {
  const spec = {
    sample_rate: 22050,
    frame_times_s: [0, 1],
    band_edges_hz: [20, 200, 2000, 11025],
    db: [[-120, -60, 0], [-30, -30, -30]],
    db_floor: -120,
    method: 'test',
  }
  it('maps frames to columns and puts low bands at the bottom', () => {
    const { width, height, data } = spectrogramPixels(spec, 90)
    expect([width, height, data.length]).toEqual([2, 3, 24])
    const px = (x: number, y: number) => Array.from(data.slice((y * width + x) * 4, (y * width + x) * 4 + 4))
    expect(px(0, 0)).toEqual([...colourFor(1), 255]) // frame 0, top row = highest band (0 dB)
    expect(px(0, 2)).toEqual([...colourFor(0), 255]) // lowest band, below the 90 dB range
  })
  it('clamps colours and handles non-finite input', () => {
    expect(colourFor(-1)).toEqual(colourFor(0))
    expect(colourFor(2)).toEqual(colourFor(1))
    expect(colourFor(Number.NaN)).toEqual(colourFor(0))
  })
  it('places frequency ticks on the log axis', () => {
    const t = frequencyTicks(spec.band_edges_hz)
    expect(t[0]).toEqual({ hz: 50, frac: expect.closeTo(Math.log(50 / 20) / Math.log(11025 / 20), 6) })
    expect(t.every(x => x.frac >= 0 && x.frac <= 1)).toBe(true)
  })
})
