// Sends a Content-Security-Policy header with every rendered HTML page (production server
// only: `nuxt dev` relies on inline scripts and a websocket for hot reload). Computed per
// response because the API base is runtime config (NUXT_PUBLIC_API_BASE) and the inline
// bootstrap script that carries it is hashed, so no 'unsafe-inline' is needed.
import { apiOrigins, buildCsp, inlineScriptHashes } from '../../lib/csp'

export default defineNitroPlugin((nitroApp) => {
  if (import.meta.dev) return
  nitroApp.hooks.hook('render:response', (response, { event }) => {
    if (typeof response.body !== 'string') return
    const apiBase = String(useRuntimeConfig(event).public.apiBase ?? '')
    response.headers ??= {}
    response.headers['content-security-policy'] = buildCsp({
      apiOrigins: apiOrigins(apiBase),
      scriptHashes: inlineScriptHashes(response.body),
    })
  })
})
