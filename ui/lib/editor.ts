/** Helpers for the plain-textarea MusicaScript editor (1-based line/column, like the compiler). */
import type { Diagnostic } from './types'

/** Character offset of (line, column); clamps to the text. Column 0 means "start of line". */
export function offsetOf(text: string, line: number, column: number): number {
  if (line <= 1 && column <= 1) return 0
  let off = 0
  for (let l = 1; l < line; l++) {
    const nl = text.indexOf('\n', off)
    if (nl < 0) return text.length
    off = nl + 1
  }
  const lineEnd = text.indexOf('\n', off)
  const end = lineEnd < 0 ? text.length : lineEnd
  return Math.min(off + Math.max(column - 1, 0), end)
}

/** 1-based (line, column) of a character offset. */
export function positionOf(text: string, offset: number): { line: number, column: number } {
  const before = text.slice(0, Math.max(0, offset))
  const line = before.split('\n').length
  const column = offset - (before.lastIndexOf('\n') + 1) + 1
  return { line, column }
}

export type Marker = 'error' | 'warning' | 'info'

/** Most severe diagnostic per line, for gutter markers. */
export function markersByLine(diags: Diagnostic[]): Map<number, Marker> {
  const rank: Record<Marker, number> = { error: 3, warning: 2, info: 1 }
  const out = new Map<number, Marker>()
  for (const d of diags) {
    if (!d.line) continue
    const sev: Marker = d.severity === 'error' ? 'error' : d.severity === 'warning' ? 'warning' : 'info'
    const cur = out.get(d.line)
    if (!cur || rank[sev] > rank[cur]) out.set(d.line, sev)
  }
  return out
}

export function sortDiagnostics(diags: Diagnostic[]): Diagnostic[] {
  return [...diags].sort((a, b) => (a.line || 1e9) - (b.line || 1e9) || a.column - b.column)
}

export function hasErrors(diags: Diagnostic[]): boolean {
  return diags.some(d => d.severity === 'error')
}
