import { defineConfig, devices } from '@playwright/test'

// E2E against a real backend (`musica serve`, started by e2e/global-setup.ts on a temporary
// MUSICASCRIPT_HOME, rule-based provider only: no LLM calls) and the built UI
// (`pnpm e2e` runs `nuxt build` first).
const API_PORT = Number(process.env.E2E_API_PORT ?? 8766)
const UI_PORT = Number(process.env.E2E_UI_PORT ?? 3123)
process.env.E2E_API_PORT = String(API_PORT)
process.env.E2E_UI_PORT = String(UI_PORT)

export default defineConfig({
  testDir: './e2e',
  timeout: 240_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  globalSetup: './e2e/global-setup.ts',
  use: {
    baseURL: `http://127.0.0.1:${UI_PORT}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 1000 } } }],
  webServer: {
    command: 'node .output/server/index.mjs',
    url: `http://127.0.0.1:${UI_PORT}`,
    reuseExistingServer: false,
    timeout: 60_000,
    env: {
      HOST: '127.0.0.1',
      PORT: String(UI_PORT),
      NUXT_PUBLIC_API_BASE: `http://127.0.0.1:${API_PORT}`,
    },
  },
})
