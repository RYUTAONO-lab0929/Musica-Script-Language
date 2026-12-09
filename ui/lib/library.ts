/**
 * Pure helpers for the Composer Library and the Music History Explorer: grouping claims,
 * flattening measured data for tables, and laying profiles out on a time axis. Nothing here
 * adds information: every value shown comes from the profile files served by the API.
 */
import { formatValue } from './format'
import type { Claim, ProfileDetail, ProfileSummary } from './types-library'

export function dimensionLabel(d: string): string {
  const s = d.replace(/_/g, ' ')
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function claimsByDimension(p: Pick<ProfileDetail, 'profile'>): { dimension: string, label: string, claims: Claim[] }[] {
  const dims = p.profile.dimensions ?? {}
  return Object.entries(dims)
    .filter(([, cs]) => Array.isArray(cs) && cs.length > 0)
    .map(([d, claims]) => ({ dimension: d, label: dimensionLabel(d), claims }))
}

export interface DataRow {
  path: string
  value: string
}

/** Leaves of a nested JSON value as `a.b.c = value` rows (arrays of scalars stay one row).
 *  At most `maxRows` rows; `truncated` tells the caller that more exist. */
export function flattenData(v: unknown, maxRows = 500): { rows: DataRow[], truncated: boolean } {
  const rows: DataRow[] = []
  let truncated = false
  const walk = (x: unknown, path: string) => {
    if (rows.length >= maxRows) {
      truncated = true
      return
    }
    const leafArray = Array.isArray(x) && x.every(e => typeof e !== 'object' || e === null)
    if (x !== null && typeof x === 'object' && !leafArray) {
      const entries = Array.isArray(x) ? x.map((e, i) => [String(i), e] as const) : Object.entries(x)
      if (!entries.length) rows.push({ path: path || '(value)', value: Array.isArray(x) ? '[]' : '{}' })
      for (const [k, e] of entries) {
        walk(e, path ? `${path}.${k}` : k)
        if (truncated) return
      }
      return
    }
    rows.push({ path: path || '(value)', value: formatValue(x) })
  }
  walk(v, '')
  return { rows, truncated }
}

export function profileMatches(p: ProfileSummary, kind: string, tag: string): boolean {
  if (kind && p.kind !== kind) return false
  if (tag && !p.scope.styles.includes(tag) && !p.scope.cultures.includes(tag)) return false
  return true
}

/** Style and culture tags used by any profile, sorted. */
export function profileTags(ps: ProfileSummary[]): string[] {
  return [...new Set(ps.flatMap(p => [...p.scope.styles, ...p.scope.cultures]))].sort()
}

/** A stated period as text; a missing bound is said, not filled in. */
export function periodText(p: { start: number | null, end: number | null } | null | undefined): string {
  if (!p || (p.start === null && p.end === null)) return ''
  if (p.end === null) return `from ${p.start}`
  if (p.start === null) return `until ${p.end}`
  return `${p.start}–${p.end}`
}

export interface TimelineRow {
  id: string
  name: string
  kind: string
  start: number
  end: number
  label: string | null
  /** the period as stated: `1685–1750`, `from 1950` or `until 1950` */
  text: string
  /** 1 when listed under its parent profile */
  depth: number
}

export interface Timeline {
  domain: [number, number]
  rows: TimelineRow[]
  /** profiles whose scope states no period (nothing is inferred for them) */
  undated: ProfileSummary[]
}

const STEP = 50

/** Profiles with a stated period, oldest first, work groups right after their parent. Only
 *  the profile's own `scope.period` is used: a work group without one is listed as undated,
 *  not given its parent's dates. A missing start or end makes a one-year span at the other. */
export function buildTimeline(ps: ProfileSummary[]): Timeline {
  const dated: TimelineRow[] = []
  const undated: ProfileSummary[] = []
  for (const p of ps) {
    const s = p.scope.period?.start ?? null
    const e = p.scope.period?.end ?? null
    if (s === null && e === null) {
      undated.push(p)
      continue
    }
    const start = (s ?? e) as number
    const end = (e ?? s) as number
    const text = periodText({ start: s, end: e })
    dated.push({ id: p.id, name: p.name, kind: p.kind, start, end, label: p.scope.period?.label ?? null, text, depth: 0 })
  }
  const byStart = (a: TimelineRow, b: TimelineRow) => a.start - b.start || a.end - b.end || a.id.localeCompare(b.id)
  const ids = new Set(dated.map(r => r.id))
  const parentOf = new Map(ps.map(p => [p.id, p.parent]))
  const top = dated.filter(r => !parentOf.get(r.id) || !ids.has(parentOf.get(r.id) as string)).sort(byStart)
  const rows: TimelineRow[] = []
  for (const t of top) {
    rows.push(t)
    for (const c of dated.filter(r => parentOf.get(r.id) === t.id).sort(byStart)) {
      rows.push({ ...c, depth: 1 })
    }
  }
  undated.sort((a, b) => a.id.localeCompare(b.id))
  if (!rows.length) return { domain: [0, STEP], rows, undated }
  const lo = Math.floor(Math.min(...rows.map(r => r.start)) / STEP) * STEP
  const hi = Math.ceil((Math.max(...rows.map(r => r.end)) + 1) / STEP) * STEP
  return { domain: [lo, hi], rows, undated }
}

export function yearToX(year: number, domain: [number, number], width: number): number {
  const [lo, hi] = domain
  return ((year - lo) / (hi - lo || 1)) * width
}

/** Evenly spaced tick years from the first to the last year of the domain (both multiples of
 *  50, as `buildTimeline` makes them), at most 17 ticks. The step is a multiple of 50 that
 *  divides the span, so the ticks can be laid out with equal gaps. */
export function axisTicks(domain: [number, number]): number[] {
  const [lo, hi] = domain
  const n = Math.max(1, Math.round((hi - lo) / STEP))
  let k = 1
  while (n / k > 16 || n % k !== 0) k++
  const out: number[] = []
  for (let i = 0; i <= n / k; i++) out.push(lo + i * k * STEP)
  return out
}
