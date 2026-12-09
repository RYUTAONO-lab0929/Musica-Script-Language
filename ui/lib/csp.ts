/**
 * Content-Security-Policy for the Studio page (defence in depth; the API's own
 * loopback/Host/Origin checks remain the real gate). Pure functions, used by
 * server/plugins/csp.ts and unit-tested.
 */
import { createHash } from 'node:crypto'
import { defaultApiBase } from './api'

/** Origins the page may fetch from and play audio from: the configured API base, or both
 *  defaults the client may pick (`defaultApiBase` depends on the page's hostname). */
export function apiOrigins(apiBase: string): string[] {
  if (apiBase) return [new URL(apiBase).origin]
  return [new URL(defaultApiBase('127.0.0.1')).origin, new URL(defaultApiBase('localhost')).origin]
}

const SCRIPT_RE = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi

/** 'sha256-…' sources for the executable inline scripts in `html` (Nuxt's runtime-config
 *  bootstrap). Scripts with `src` or a non-JavaScript `type` (JSON payloads) are skipped. */
export function inlineScriptHashes(html: string): string[] {
  const out: string[] = []
  for (const m of html.matchAll(SCRIPT_RE)) {
    const attrs = m[1] ?? ''
    if (/\bsrc\s*=/i.test(attrs)) continue
    const type = /\btype\s*=\s*["']?([^"'\s>]+)/i.exec(attrs)?.[1]?.toLowerCase()
    if (type && type !== 'module' && type !== 'text/javascript') continue
    out.push(`'sha256-${createHash('sha256').update(m[2] ?? '', 'utf8').digest('base64')}'`)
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
