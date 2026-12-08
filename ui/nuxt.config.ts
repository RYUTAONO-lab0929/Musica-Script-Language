// MusicaScript Composition Studio: a client-rendered app that talks to the loopback-only API
// (`uv run musica serve`). No server-side proxy: the browser calls the API directly, so the
// API's own loopback/Host/Origin/Sec-Fetch-Site checks stay the only gate.
export default defineNuxtConfig({
  ssr: false,
  components: [{ path: '~/components', pathPrefix: false }],
  devtools: { enabled: false },
  app: {
    head: {
      title: 'MusicaScript Studio',
      htmlAttrs: { lang: 'en' },
      meta: [
        { name: 'viewport', content: 'width=device-width, initial-scale=1' },
        { name: 'color-scheme', content: 'light dark' },
        { name: 'referrer', content: 'no-referrer' },
      ],
    },
  },
  css: ['~/assets/css/main.css'],
  runtimeConfig: {
    public: {
      // Override with NUXT_PUBLIC_API_BASE. Empty: http://127.0.0.1:8765 (or localhost:8765
      // when the page itself is served from localhost; page and API must be the same site).
      apiBase: '',
    },
  },
  compatibilityDate: '2026-12-01',
  typescript: { strict: true },
  telemetry: false,
})
