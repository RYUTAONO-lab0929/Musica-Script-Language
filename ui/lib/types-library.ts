/**
 * Types for the read-only endpoints behind the library, asset, history, analysis and
 * diagnostics screens (#30). Only fields the UI reads are typed.
 */
import type { HistoryItem, JobKind, JobStatus } from './types'

// ---------------------------------------------------------------- knowledge profiles

export type ProfileKind = 'composer' | 'period' | 'work-group' | 'culture'

export interface ProfilePeriod {
  start: number | null
  end: number | null
  label: string | null
}

export interface ProfileScope {
  tunings: string[]
  styles: string[]
  period: ProfilePeriod | null
  cultures: string[]
}

export interface ProfileSummary {
  id: string
  kind: ProfileKind
  name: string
  summary: string | null
  parent: string | null
  origin: { kind: string, name: string }
  scope: ProfileScope
  claims: number
  dimensions: string[]
  sources: number
  /** true when a claim cites committed derived (measured) data */
  measured: boolean
}

export interface ProfileList {
  total: number
  profiles: ProfileSummary[]
  catalog: { profiles: number, sources: number, packs: string[], errors: number, warnings: number }
}

export interface Citation {
  id: string
  locator?: string
}

export interface Claim {
  id: string
  statement: string
  sources: Citation[]
  status: 'established' | 'supported' | 'contested' | 'hypothesis'
  confidence: 'high' | 'medium' | 'low'
  rules?: { rule: string, kind: string }[]
  algorithms?: { id: string, status: string }[]
  notes?: string
}

export interface KnowledgeSource {
  id: string
  type: string
  title: string
  author?: string[]
  year?: number
  publisher?: string
  url?: string
  license: string
  retrieved: string
  stored_in_repo?: string
  notes?: string
  pack: string | null
  cited_by: string[]
}

export interface DerivedEvidence {
  source: string
  file: string
  key: string
  claims: string[]
  data?: unknown
  error?: string
  format?: string | null
  generator?: Record<string, unknown> | null
  input?: Record<string, unknown> | null
  method?: unknown
}

/** `sources` is the list of cited sources here (a count in the summary). */
export interface ProfileDetail extends Omit<ProfileSummary, 'sources'> {
  file: string
  profile: {
    id: string
    limitations: string[]
    dimensions?: Record<string, Claim[]>
    [k: string]: unknown
  }
  children: string[]
  sources: KnowledgeSource[]
  evidence: DerivedEvidence[]
  reports: string[]
  issues: { level: string, file: string, where: string, message: string }[]
}

export interface EvidenceReportInfo {
  id: string
  title: string
  /** Issue named in the report title (`#<n>`); null for Definition of Done row reports. */
  issue: number | null
  /** Definition of Done row named in the report title (`DoD <n>`); null otherwise. */
  dod_row: number | null
  bytes: number
  profiles: string[]
}

export interface EvidenceList {
  available: boolean
  total: number
  reports: EvidenceReportInfo[]
}

export interface EvidenceReport {
  id: string
  title: string
  /** Issue named in the report title (`#<n>`); null for Definition of Done row reports. */
  issue: number | null
  /** Definition of Done row named in the report title (`DoD <n>`); null otherwise. */
  dod_row: number | null
  bytes: number
  text: string
}

// ---------------------------------------------------------------- assets (public view only)

export interface PublicAsset {
  id: string
  kind: string
  name: string
  meta: Record<string, unknown>
  parameters: Record<string, unknown>[]
}

export interface AssetList {
  schema: string
  total: number
  assets: PublicAsset[]
}

// ---------------------------------------------------------------- history query, diagnostics

export interface HistoryQuery {
  status?: JobStatus[]
  kind?: JobKind[]
  limit?: number
  offset?: number
}

export interface HistoryItemFull extends HistoryItem {
  started_at: number | null
  finished_at: number | null
  expired_at: number | null
  source_hash: string | null
  max_iters: number | null
  files: string[] | null
  bytes: number | null
  url: string
}

export interface HistoryPage {
  total: number
  limit: number
  offset: number
  jobs: HistoryItemFull[]
}

export interface SystemDiagnostics {
  platform: Record<string, string>
  dependencies: {
    core: { name: string, version: string | null }[]
    optional: { name: string, extra: string, purpose: string, version: string | null }[]
  }
  plugin_hosts: { name: string, formats: string[], available: boolean }[]
  tools: { name: string, purpose: string, available: boolean, found: string | null }[]
  assets: { present: boolean, total: number, by_kind: Record<string, number> }
  knowledge: { profiles: number, sources: number, errors: number, warnings: number, evidence_reports: number }
  storage: {
    jobs_bytes: number | null
    max_jobs_bytes: number | null
    max_retained_jobs: number
    disk_free_bytes: number | null
    disk_total_bytes: number | null
    min_free_bytes: number
    low_disk: boolean | null
  }
}
