/**
 * Thin client for the loopback-only MusicaScript API. No credentials are ever sent:
 * the backend has no field for them and provider opt-in happens server-side.
 */
import type {
  AnalyzeResponse,
  CheckResponse,
  ComposeRequest,
  Diagnostics,
  DossierDetail,
  DossierList,
  HistoryResponse,
  Job,
  MusicIR,
  SampleRate,
} from './types'
import type {
  AssetList,
  EvidenceList,
  EvidenceReport,
  HistoryPage,
  HistoryQuery,
  ProfileDetail,
  ProfileList,
  PublicAsset,
  SystemDiagnostics,
} from './types-library'
import { FINAL_STATUSES } from './types'

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly detail?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>

/** The default backend address for a page served from `hostname`.
 *  Page and API must be the same *site* (the API refuses `Sec-Fetch-Site: cross-site`),
 *  so a page on `localhost` talks to `localhost` and anything else to `127.0.0.1`. */
export function defaultApiBase(hostname: string, port = 8765): string {
  const host = hostname === 'localhost' ? 'localhost' : '127.0.0.1'
  return `http://${host}:${port}`
}

function detailMessage(detail: unknown, status: number): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc, msg}]
    return detail
      .map((d: { loc?: unknown[], msg?: string }) =>
        [Array.isArray(d.loc) ? d.loc.slice(1).join('.') : '', d.msg].filter(Boolean).join(': '),
      )
      .join('; ')
  }
  return `HTTP ${status}`
}

type QueryValue = string | number | readonly (string | number)[] | null | undefined

/** `?a=1&b=x&b=y` from the set values (arrays repeat the key); '' when nothing is set. */
export function queryString(params: Record<string, QueryValue>): string {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue
    if (Array.isArray(v)) v.forEach(x => q.append(k, String(x)))
    else q.append(k, String(v))
  }
  const s = q.toString()
  return s ? `?${s}` : ''
}

export function createApi(base: string, fetchImpl: FetchLike = (i, o) => fetch(i, o)) {
  const root = base.replace(/\/+$/, '')

  async function request<T>(path: string, init?: RequestInit): Promise<T> {
    let res: Response
    try {
      res = await fetchImpl(root + path, init)
    }
    catch (e) {
      throw new ApiError(
        `cannot reach the MusicaScript API at ${root} (is \`uv run musica serve\` running?)`,
        0,
        e,
      )
    }
    const isJson = (res.headers.get('content-type') ?? '').includes('application/json')
    const body: unknown = isJson ? await res.json() : await res.text()
    if (!res.ok) {
      const detail = isJson ? (body as { detail?: unknown }).detail : body
      throw new ApiError(detailMessage(detail, res.status), res.status, detail)
    }
    return body as T
  }

  function post<T>(path: string, body: unknown): Promise<T> {
    return request<T>(path, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
    })
  }

  return {
    base: root,
    /** Absolute URL for a job-relative URL returned by the API (e.g. `files.mix`). */
    url: (path: string) => root + path,
    health: () => request<{ status: string }>('/health'),
    diagnostics: () => request<Diagnostics>('/diagnostics'),
    check: (source: string) => post<CheckResponse>('/check', { source }),
    format: (source: string) => post<{ source: string, changed: boolean }>('/format', { source }),
    render: (source: string, sampleRate: SampleRate) =>
      post<Job>('/render', { source, sample_rate: sampleRate }),
    compose: (req: ComposeRequest) => post<Job>('/compose', req),
    job: (id: string) => request<Job>(`/jobs/${encodeURIComponent(id)}`),
    cancel: (id: string) => post<Job>(`/jobs/${encodeURIComponent(id)}/cancel`, {}),
    history: (limit = 20) => request<HistoryResponse>(`/jobs?limit=${limit}`),
    text: (path: string) => request<string>(path),
    ir: (path: string) => request<MusicIR>(path),
    analyze: (jobId: string, maxFrames = 512, nBands = 128) =>
      post<AnalyzeResponse>('/analyze', { job_id: jobId, max_frames: maxFrames, n_bands: nBands }),
    /** `/analyze` of one file of a job (`file`: e.g. `stems/a.wav`; null: the mix). */
    analyzeFile: (jobId: string, file: string | null, maxFrames = 256, nBands = 64) =>
      post<AnalyzeResponse>('/analyze', {
        job_id: jobId,
        max_frames: maxFrames,
        n_bands: nBands,
        ...(file ? { file } : {}),
      }),
    jobs: (q: HistoryQuery = {}) =>
      request<HistoryPage>(
        `/jobs${queryString({ status: q.status, kind: q.kind, limit: q.limit, offset: q.offset })}`,
      ),
    systemDiagnostics: () => request<SystemDiagnostics>('/diagnostics/system'),
    profiles: (q = '', kind: string | null = null) =>
      request<ProfileList>(`/profiles${queryString({ q, kind })}`),
    profile: (id: string) => request<ProfileDetail>(`/profiles/${encodeURIComponent(id)}`),
    evidenceList: () => request<EvidenceList>('/evidence'),
    evidence: (id: string) => request<EvidenceReport>(`/evidence/${encodeURIComponent(id)}`),
    assets: (q = '', kind: string | null = null, limit = 200) =>
      request<AssetList>(`/assets${queryString({ q, kind, limit })}`),
    asset: (id: string) => request<PublicAsset>(`/assets/${encodeURIComponent(id)}`),
    /** Reference dossiers in the server's local store (#196): ids and summaries, never paths. */
    dossiers: () => request<DossierList>('/dossiers'),
    dossier: (id: string) => request<DossierDetail>(`/dossiers/${encodeURIComponent(id)}`),
  }
}

export type Api = ReturnType<typeof createApi>

export function isFinal(job: Pick<Job, 'status'>): boolean {
  return FINAL_STATUSES.includes(job.status)
}

export interface PollOptions {
  intervalMs?: number
  timeoutMs?: number
  signal?: AbortSignal
  onUpdate?: (job: Job) => void
  sleep?: (ms: number) => Promise<void>
}

/** Poll `GET /jobs/{id}` until the job reaches a final state. */
export async function pollJob(api: Pick<Api, 'job'>, id: string, opts: PollOptions = {}): Promise<Job> {
  const interval = opts.intervalMs ?? 500
  const timeout = opts.timeoutMs ?? 30 * 60 * 1000
  const sleep = opts.sleep ?? ((ms: number) => new Promise<void>(r => setTimeout(r, ms)))
  const t0 = Date.now()
  for (;;) {
    if (opts.signal?.aborted) throw new DOMException('polling aborted', 'AbortError')
    const job = await api.job(id)
    opts.onUpdate?.(job)
    if (isFinal(job)) return job
    if (Date.now() - t0 > timeout) throw new ApiError(`job ${id} did not finish in time`, 0)
    await sleep(interval)
  }
}

/** `/analyze` answered 409 because a request for another job took the analysis slot (#161). */
export function isSuperseded(e: unknown): boolean {
  return e instanceof ApiError && e.status === 409 && /superseded/i.test(e.message)
}

/** Run an `/analyze` request; when it is superseded (#170) while its result is still the one on
 *  screen (`stillShown()`), retry it once. Resolves null when superseded and no longer shown:
 *  nobody wants that answer, so the 409 is dropped instead of reported. A second 409, and any
 *  other error, rejects. */
export async function analyzeShown<T>(run: () => Promise<T>, stillShown: () => boolean): Promise<T | null> {
  try {
    return await run()
  }
  catch (e) {
    if (!isSuperseded(e)) throw e
    if (!stillShown()) return null
  }
  try {
    return await run()
  }
  catch (e) {
    if (isSuperseded(e) && !stillShown()) return null
    throw e
  }
}
