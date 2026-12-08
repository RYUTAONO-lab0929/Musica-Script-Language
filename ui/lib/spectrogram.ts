/**
 * Spectrogram rendering helpers. The data comes from the backend (`POST /analyze`, computed by
 * `musicascript.analysis.spectrogram_file`): db[frame][band] in dBFS over log-spaced bands.
 * Here we only map dB to colour; no audio analysis happens in the browser.
 */
import type { Spectrogram } from './types'

type RGB = [number, number, number]

// Perceptually ordered dark→light ramp (monotonic luminance), readable in both themes.
const STOPS: RGB[] = [
  [8, 10, 20],
  [38, 30, 92],
  [110, 40, 130],
  [190, 70, 100],
  [240, 140, 60],
  [250, 230, 150],
]

export function colourFor(t: number): RGB {
  const x = Math.min(1, Math.max(0, Number.isFinite(t) ? t : 0)) * (STOPS.length - 1)
  const i = Math.min(STOPS.length - 2, Math.floor(x))
  const u = x - i
  const a = STOPS[i]!, b = STOPS[i + 1]!
  return [0, 1, 2].map(k => Math.round(a[k]! + (b[k]! - a[k]!) * u)) as RGB
}

/** Fill an RGBA buffer (width = frames, height = bands, low frequencies at the bottom). */
export function spectrogramPixels(spec: Spectrogram, rangeDb = 90): { width: number, height: number, data: Uint8ClampedArray<ArrayBuffer> } {
  const width = spec.db.length
  const height = width ? spec.db[0]!.length : 0
  const data = new Uint8ClampedArray(new ArrayBuffer(width * height * 4))
  let top = -Infinity
  for (const col of spec.db) for (const v of col) if (v > top) top = v
  if (!Number.isFinite(top)) top = 0
  const floor = Math.max(spec.db_floor, top - rangeDb)
  for (let x = 0; x < width; x++) {
    const col = spec.db[x]!
    for (let b = 0; b < height; b++) {
      const t = (col[b]! - floor) / Math.max(top - floor, 1e-9)
      const [r, g, bl] = colourFor(t)
      const y = height - 1 - b
      const o = (y * width + x) * 4
      data[o] = r
      data[o + 1] = g
      data[o + 2] = bl
      data[o + 3] = 255
    }
  }
  return { width, height, data }
}

/** Frequency labels at roughly decade/octave positions for the log band axis. */
export function frequencyTicks(edges: number[]): { hz: number, frac: number }[] {
  if (edges.length < 2) return []
  const lo = Math.log(edges[0]!), hi = Math.log(edges[edges.length - 1]!)
  return [50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
    .filter(f => f >= edges[0]! && f <= edges[edges.length - 1]!)
    .map(hz => ({ hz, frac: (Math.log(hz) - lo) / (hi - lo) }))
}

export function formatHz(hz: number): string {
  return hz >= 1000 ? `${hz / 1000}k` : `${hz}`
}
