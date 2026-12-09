/**
 * The reference dossier and anti-copy result of a compose job (#157, #196), read defensively
 * from `job.result` (`dossier`, `anti_copy`, `warnings`; see agent/dossier.py `result_fields`
 * and references/anticopy.py). Everything here is model- or source-derived data: components
 * show it as plain text only.
 */
import type { DossierCitation, DossierItem, Job } from './types'

/** The API's dossier id pattern (api/models.py ComposeBody.dossier). */
export const DOSSIER_ID_RE = /^dos-[0-9a-f]{16}$/

export function isDossierId(v: string): boolean {
  return DOSSIER_ID_RE.test(v)
}

export type AntiCopyStatus = 'checked' | 'partial' | 'not_measured' | 'not_checked' | 'unknown'

/** `pass` only for an unflagged `checked`; every incomplete check is `incomplete`, never a pass. */
export type AntiCopyTone = 'pass' | 'flagged' | 'incomplete'

export interface AntiCopyReference {
  itemId: string
  status: string
  melodic: number | null
  rhythm: number | null
  run: number | null
  flags: string[]
  notices: string[]
  flagged: boolean
}

export interface AntiCopyView {
  status: AntiCopyStatus
  /** the raw status string when it is not one the UI knows */
  rawStatus: string
  flagged: boolean
  tone: AntiCopyTone
  label: string
  explanation: string
  reason: string | null
  /**
   * Why a reported `checked` was downgraded to incomplete: the payload itself says some
   * part was not checked (#230). Empty when nothing contradicts the status.
   */
  contradictions: string[]
  flaggedItems: string[]
  references: AntiCopyReference[]
  notChecked: { itemId: string, reason: string }[]
  linesNotMeasured: string[]
  linesNotChecked: string[]
  truncated: string[]
  thresholds: { name: string, value: string }[]
  revisionRequested: boolean
  revisionStopped: string | null
}

export interface DossierResultView {
  dossierId: string
  contentHash: string | null
  itemsTotal: number | null
  itemsShown: number | null
  itemsCited: string[]
  rejected: string[]
  licence: Record<string, unknown> | null
  antiCopy: AntiCopyView
  warnings: string[]
}

type Rec = Record<string, unknown>

function rec(v: unknown): Rec | null {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Rec) : null
}

function str(v: unknown): string | null {
  return typeof v === 'string' ? v : null
}

function num(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

function strings(v: unknown): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []
}

/** Any value as display text (objects as JSON); never markup. */
export function asText(v: unknown): string {
  if (typeof v === 'string') return v
  if (v === null || v === undefined) return ''
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  try {
    return JSON.stringify(v)
  }
  catch {
    return String(v)
  }
}

const KNOWN: readonly AntiCopyStatus[] = ['checked', 'partial', 'not_measured', 'not_checked']

const LABELS: Record<AntiCopyStatus, string> = {
  checked: 'Checked',
  partial: 'Partial check: not a pass',
  not_measured: 'Not measured: not a pass',
  not_checked: 'Not checked: not a pass',
  unknown: 'Unknown status: not a pass',
}

const EXPLANATIONS: Record<AntiCopyStatus, string> = {
  checked: 'Every reference with note data was compared and every generated track was measured.',
  partial: 'Some references or tracks were left out or cut, so this is not a full check.',
  not_measured: 'No generated track was long enough to measure.',
  not_checked: 'Nothing could be compared.',
  unknown: 'The server reported a status this Studio does not know.',
}

function truncationText(t: unknown): string {
  const r = rec(t)
  if (!r) return asText(t)
  const who = str(r.item_id) ?? (r.track !== undefined ? `track ${asText(r.track)}` : 'data')
  const parts = [`${asText(r.notes_dropped ?? '?')} notes dropped`]
  if (num(r.lines_dropped)) parts.push(`${r.lines_dropped} lines dropped`)
  return `${who}: ${parts.join(', ')}`
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`
}

/** What in a `checked` payload says the check was not complete (plain words, may be empty). */
function checkedContradictions(counts: {
  notChecked: number
  truncated: number
  linesNotMeasured: number
  linesNotChecked: number
}, references: AntiCopyReference[]): string[] {
  const { notChecked, truncated, linesNotMeasured, linesNotChecked } = counts
  const out: string[] = []
  if (notChecked) out.push(`${plural(notChecked, 'reference', 'references')} not checked`)
  if (truncated) out.push(`${plural(truncated, 'part', 'parts')} cut at the size caps`)
  if (linesNotMeasured) out.push(`${plural(linesNotMeasured, 'track', 'tracks')} too short to measure`)
  if (linesNotChecked) out.push(`${plural(linesNotChecked, 'track', 'tracks')} not checked (track cap)`)
  const unchecked = references.filter(x => x.status !== 'checked')
  if (unchecked.length) {
    const statuses = [...new Set(unchecked.map(x => x.status || 'no status'))].join(', ')
    out.push(`${plural(unchecked.length, 'reference', 'references')} with status ${statuses}`)
  }
  return out
}

export function antiCopyView(raw: unknown): AntiCopyView {
  const r = rec(raw) ?? {}
  const rawStatus = str(r.status) ?? ''
  const reported: AntiCopyStatus = (KNOWN as readonly string[]).includes(rawStatus)
    ? (rawStatus as AntiCopyStatus)
    : 'unknown'
  const references: AntiCopyReference[] = (Array.isArray(r.references) ? r.references : [])
    .map(rec)
    .filter((x): x is Rec => x !== null)
    .map(x => ({
      itemId: asText(x.item_id),
      status: asText(x.status),
      melodic: num(x.melodic_ngram_containment),
      rhythm: num(x.rhythm_ngram_containment),
      run: num(x.longest_common_interval_run),
      flags: strings(x.flags),
      notices: strings(x.notices),
      flagged: x.flagged === true,
    }))
  const flaggedItems = strings(r.flagged_items)
  const gen = rec(r.generated) ?? {}
  const revision = rec(r.revision) ?? {}
  const th = rec(r.thresholds) ?? {}
  const notChecked = (Array.isArray(r.not_checked) ? r.not_checked : [])
    .map(rec)
    .filter((x): x is Rec => x !== null)
    .map(x => ({ itemId: asText(x.item_id), reason: asText(x.reason) }))
  const linesNotMeasured = strings(gen.lines_not_measured)
  const linesNotChecked = strings(gen.lines_not_checked)
  const truncated = (Array.isArray(r.truncated) ? r.truncated : []).map(truncationText)
  // The server never reports `checked` with any of these, but if it did the UI must not show
  // a pass: the payload itself says the check was incomplete (#230).
  const contradictions = rawStatus === 'checked'
    ? checkedContradictions({
        notChecked: notChecked.length,
        truncated: truncated.length,
        linesNotMeasured: linesNotMeasured.length,
        linesNotChecked: linesNotChecked.length,
      }, references)
    : []
  const status: AntiCopyStatus = contradictions.length ? 'partial' : reported
  const flagged = r.flagged === true || flaggedItems.length > 0 || references.some(x => x.flagged)
  const tone: AntiCopyTone = flagged ? 'flagged' : status === 'checked' ? 'pass' : 'incomplete'
  const label = flagged
    ? `Flagged: overlap above the thresholds (${LABELS[status].toLowerCase()})`
    : status === 'checked'
      ? 'Checked: no overlap above the thresholds'
      : contradictions.length
        ? 'Reported as checked, but incomplete: not a pass'
        : LABELS[status]
  const explanation = contradictions.length
    ? `The server reported this check as complete, but the result itself shows ${contradictions.join('; ')}, so it is not a full check.`
    : EXPLANATIONS[status]
  return {
    status,
    rawStatus,
    flagged,
    tone,
    label,
    explanation,
    reason: str(r.reason),
    contradictions,
    flaggedItems,
    references,
    notChecked,
    linesNotMeasured,
    linesNotChecked,
    truncated,
    thresholds: Object.entries(th).map(([name, value]) => ({ name, value: asText(value) })),
    revisionRequested: revision.requested === true,
    revisionStopped: str(revision.stopped),
  }
}

/** The dossier part of a compose job's result, or null when the job had no dossier. */
export function dossierResult(job: Pick<Job, 'kind' | 'result'> | null | undefined): DossierResultView | null {
  if (!job || job.kind !== 'compose') return null
  const result = rec(job.result)
  const prov = rec(result?.dossier)
  if (!result || !prov) return null
  return {
    dossierId: asText(prov.dossier_id),
    contentHash: str(prov.content_hash),
    itemsTotal: num(prov.items_total),
    itemsShown: num(prov.items_shown),
    itemsCited: strings(prov.items_cited),
    rejected: strings(prov.rejected_item_ids),
    licence: rec(prov.licence),
    antiCopy: antiCopyView(result.anti_copy),
    warnings: (Array.isArray(result.warnings) ? result.warnings : []).map(asText).filter(Boolean),
  }
}

type LicenceFlag = 'non_commercial' | 'share_alike' | 'no_derivatives' | 'attribution_required'
type LicenceFlags = { [K in LicenceFlag]?: unknown } | null | undefined

/**
 * The licence restrictions that limit how the result may be used, in plain words, for the
 * warning style (#230): non-commercial and no-derivatives.
 */
export function licenceWarnings(l: LicenceFlags): string[] {
  if (!l) return []
  const out: string[] = []
  if (l.non_commercial === true) out.push('non-commercial: not for commercial use')
  if (l.no_derivatives === true) out.push('no derivatives: do not share changed or derived versions')
  return out
}

/** The other licence conditions as short words (`share-alike`, `attribution required`). */
export function licenceNotes(l: LicenceFlags): string[] {
  if (!l) return []
  const out: string[] = []
  if (l.share_alike === true) out.push('share-alike')
  if (l.attribution_required === true) out.push('attribution required')
  return out
}

/** The item's source as one line of text. */
export function citationText(c: DossierCitation | null | undefined): string {
  if (!c) return ''
  if (c.dataset) return c.path ? `${c.dataset}: ${c.path}` : c.dataset
  if (c.url) return c.retrieved_at ? `${c.url} (retrieved ${c.retrieved_at})` : c.url
  if (c.user_file) return `user file: ${c.user_file}`
  return asText(c)
}

/** A link target for the item, only for plain http(s) URLs (never `javascript:` and the like). */
export function citationHref(c: DossierCitation | null | undefined): string | null {
  const u = c?.url
  if (!u) return null
  try {
    const parsed = new URL(u)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null
  }
  catch {
    return null
  }
}

/** The cited ids resolved against the dossier's items (null where the item is unknown). */
export function citedItems(ids: string[], items: DossierItem[] | null): { id: string, item: DossierItem | null }[] {
  const byId = new Map((items ?? []).map(it => [it.id, it]))
  return ids.map(id => ({ id, item: byId.get(id) ?? null }))
}
