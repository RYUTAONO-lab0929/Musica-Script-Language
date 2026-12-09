import { createHash } from 'node:crypto'
import { describe, expect, it } from 'vitest'
import { apiOrigins, buildCsp, inlineScriptHashes } from '~/lib/csp'

describe('csp', () => {
  it('allows only the configured API origin, or both loopback defaults', () => {
    expect(apiOrigins('http://127.0.0.1:8766/')).toEqual(['http://127.0.0.1:8766'])
    expect(apiOrigins('')).toEqual(['http://127.0.0.1:8765', 'http://localhost:8765'])
  })

  it('hashes executable inline scripts only', () => {
    const boot = 'window.__NUXT__={};window.__NUXT__.config={public:{apiBase:""}}'
    const html = `<script type="module" src="/_nuxt/a.js" crossorigin></script>
<script id="unhead:payload" type="application/json">{"title":"x"}</script>
<script>${boot}</script>`
    const want = `'sha256-${createHash('sha256').update(boot).digest('base64')}'`
    expect(inlineScriptHashes(html)).toEqual([want])
  })

  it('builds a policy without unsafe-inline', () => {
    const csp = buildCsp({ apiOrigins: ['http://127.0.0.1:8765'], scriptHashes: [`'sha256-abc'`] })
    expect(csp).toContain(`default-src 'self'`)
    expect(csp).toContain(`script-src 'self' 'sha256-abc'`)
    expect(csp).toContain(`connect-src 'self' http://127.0.0.1:8765`)
    expect(csp).toContain(`media-src 'self' http://127.0.0.1:8765`)
    expect(csp).toContain(`frame-ancestors 'none'`)
    expect(csp).not.toContain('unsafe')
  })
})
