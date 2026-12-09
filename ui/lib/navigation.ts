/**
 * Screens of the Studio and their URL hash (`#/library/composer.bach`). Hash routing keeps the
 * app a single client-rendered page (no server routes, same CSP) and makes views linkable.
 */

export const VIEWS = [
  { id: 'studio', label: 'Studio' },
  { id: 'library', label: 'Composer library' },
  { id: 'explorer', label: 'Music history' },
  { id: 'assets', label: 'Assets' },
  { id: 'analysis', label: 'Analysis' },
  { id: 'settings', label: 'Render settings' },
  { id: 'history', label: 'Project history' },
  { id: 'diagnostics', label: 'Diagnostics' },
] as const

export type ViewId = (typeof VIEWS)[number]['id']

export interface Route {
  view: ViewId
  /** e.g. a profile id, an evidence report id, an asset id or a job id; null when absent */
  param: string | null
}

const IDS = new Set<string>(VIEWS.map(v => v.id))
/** Parameters are ids (profile, asset, job, report): nothing else is accepted from the URL. */
const PARAM_RE = /^[A-Za-z0-9._-]{1,120}$/

export function parseHash(hash: string): Route {
  const parts = hash.replace(/^#\/?/, '').split('/')
  const view = parts[0] ?? ''
  if (!IDS.has(view)) return { view: 'studio', param: null }
  let param: string | null = null
  if (parts.length === 2 && parts[1]) {
    let raw = parts[1]
    try {
      raw = decodeURIComponent(raw)
    }
    catch {
      raw = ''
    }
    param = PARAM_RE.test(raw) ? raw : null
  }
  return { view: view as ViewId, param }
}

export function toHash(route: Route): string {
  if (route.view === 'studio' && !route.param) return '#/studio'
  return `#/${route.view}${route.param ? `/${encodeURIComponent(route.param)}` : ''}`
}
