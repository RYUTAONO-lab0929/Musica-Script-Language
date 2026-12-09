/**
 * Content-Security-Policy for the Studio page (defence in depth; the API's own
 * loopback/Host/Origin checks remain the real gate). Pure functions, used by
 * server/plugins/csp.ts and unit-tested.
 */
import { createHash } from 'node:crypto'
import { defaultApiBase } from './api'

/** http(s) URL with a plain host name / IPv4 or a bracketed IPv6 host, optional port and a
 *  path of safe characters: nothing that could end a CSP source (`;`, `,`, spaces, quotes). */
const API_BASE_RE = /^https?:\/\/(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?(?:\/[A-Za-z0-9._~\-/]*)?$/

export function isValidApiBase(apiBase: string): boolean {
  if (!API_BASE_RE.test(apiBase)) return false
  try {
    new URL(apiBase)
    return true
  }
  catch {
    return false
  }
}

function defaultOrigins(): string[] {
  return [new URL(defaultApiBase('127.0.0.1')).origin, new URL(defaultApiBase('localhost')).origin]
}

/** Origins the page may fetch from and play audio from: the configured API base, or both
 *  defaults the client may pick (`defaultApiBase` depends on the page's hostname).
 *  An invalid base is reported through `warn` and replaced by the loopback defaults. */
export function apiOrigins(apiBase: string, warn: (msg: string) => void = () => {}): string[] {
  if (!apiBase) return defaultOrigins()
  if (!isValidApiBase(apiBase)) {
    warn(`NUXT_PUBLIC_API_BASE ${JSON.stringify(apiBase)} is not a plain http(s) URL; `
      + 'the Content-Security-Policy allows only the loopback API defaults')
    return defaultOrigins()
  }
  return [new URL(apiBase).origin]
}

/** Nuxt's runtime-config bootstrap script starts with this (see the built SPA shell). */
const NUXT_BOOTSTRAP = 'window.__NUXT__='
const SCRIPT_RE = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi

/** 'sha256-…' sources for Nuxt's inline bootstrap script only. Any other inline script
 *  (for example one injected into the head later) stays blocked until reviewed. */
export function inlineScriptHashes(html: string): string[] {
  const out: string[] = []
  for (const m of html.matchAll(SCRIPT_RE)) {
    const attrs = m[1] ?? ''
    const body = m[2] ?? ''
    if (/\b(?:src|type)\s*=/i.test(attrs) || !body.startsWith(NUXT_BOOTSTRAP)) continue
    out.push(`'sha256-${createHash('sha256').update(body, 'utf8').digest('base64')}'`)
  }
  return [...new Set(out)]
}

export function buildCsp(opts: { apiOrigins: string[], scriptHashes: string[] }): string {
  const api = opts.apiOrigins.join(' ')
  return [
    `default-src 'self'`,
    `script-src 'self' ${opts.scriptHashes.join(' ')}`.trim(),
    `style-src 'self'`,
    `img-src 'self' data:`,
    `connect-src 'self' ${api}`,
    `media-src 'self' ${api}`,
    `object-src 'none'`,
    `base-uri 'self'`,
    `form-action 'self'`,
    `frame-ancestors 'none'`,
  ].join('; ')
}
