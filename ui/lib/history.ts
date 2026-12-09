/** Query and paging for the Project History screen (`GET /jobs`). */
import type { JobKind, JobStatus } from './types'
import type { HistoryQuery } from './types-library'

export const PAGE_SIZE = 20

export function historyQuery(status: JobStatus | '', kind: JobKind | '', offset: number): HistoryQuery {
  return {
    status: status ? [status] : undefined,
    kind: kind ? [kind] : undefined,
    limit: PAGE_SIZE,
    offset: Math.max(0, Math.floor(offset)),
  }
}

export interface PageInfo {
  total: number
  /** 1-based index of the first row shown; 0 when the page is empty */
  from: number
  to: number
  hasPrev: boolean
  hasNext: boolean
  prevOffset: number
  nextOffset: number
}

export function pageInfo(p: { total: number, limit: number, offset: number, jobs: unknown[] }): PageInfo {
  const shown = p.jobs.length
  return {
    total: p.total,
    from: shown ? p.offset + 1 : 0,
    to: p.offset + shown,
    hasPrev: p.offset > 0,
    hasNext: p.offset + shown < p.total,
    prevOffset: Math.max(0, p.offset - p.limit),
    nextOffset: p.offset + p.limit,
  }
}
