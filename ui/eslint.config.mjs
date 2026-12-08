import { createConfigForNuxt } from '@nuxt/eslint-config/flat'

export default createConfigForNuxt({
  features: { stylistic: true, typescript: true },
}).append({
  ignores: ['.nuxt/**', '.output/**', 'node_modules/**', 'playwright-report/**', 'test-results/**'],
})
