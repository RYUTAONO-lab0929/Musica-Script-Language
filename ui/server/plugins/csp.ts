// Sends a Content-Security-Policy header with every rendered HTML page (production server
// only: `nuxt dev` relies on inline scripts and a websocket for hot reload). The API origin
// is runtime config (NUXT_PUBLIC_API_BASE), validated once at startup; the inline Nuxt
// bootstrap script that carries it is hashed per response, so no 'unsafe-inline' is needed.
import { apiOrigins, buildCsp, inlineScriptHashes } from '../../lib/csp'

export default defineNitroPlugin((nitroApp) => {
  if (import.meta.dev) return
  const apiBase = String(useRuntimeConfig().public.apiBase ?? '')
  const origins = apiOrigins(apiBase, msg => console.warn(`[csp] ${msg}`))
  nitroApp.hooks.hook('render:response', (response) => {
    if (typeof response.body !== 'string') return
    response.headers ??= {}
    response.headers['content-security-policy'] = buildCsp({
      apiOrigins: origins,
      scriptHashes: inlineScriptHashes(response.body),
    })
  })
})
