<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useApi } from '~/composables/useApi'
import { useStudio } from '~/composables/useStudio'
import { isDossierId, licenceWarnings } from '~/lib/dossier'
import type { DossierSummary } from '~/lib/types'

const { state, compose } = useStudio()
const api = useApi()

// Dossiers in the server's local reference store (#196). Suggestions only: an id can always be
// typed, and a server without the list (or with an empty store) just offers none.
// The server lists a bounded number (#230); `truncated` says some were left out.
const dossiers = ref<DossierSummary[]>([])
const dossiersTruncated = ref(false)
onMounted(async () => {
  try {
    const list = await api.dossiers()
    dossiers.value = list.dossiers.filter(d => !d.error)
    dossiersTruncated.value = list.truncated === true
  }
  catch {
    dossiers.value = []
  }
})
const dossierId = computed(() => state.compose.dossier.trim())
const dossierInvalid = computed(() => dossierId.value !== '' && !isDossierId(dossierId.value))
const dossierKnown = computed(() => dossiers.value.find(d => d.id === dossierId.value) ?? null)

function dossierLabel(d: DossierSummary): string {
  const req = Object.entries(d.request).map(([k, v]) => `${k}: ${v}`).join(', ')
  const flags = [
    d.non_commercial ? 'non-commercial' : '',
    d.no_derivatives ? 'no derivatives' : '',
    d.share_alike ? 'share-alike' : '',
  ].filter(Boolean)
  return [req || 'no request fields', `${d.items} items`, ...flags].join(' · ')
}
const dossierWarnings = computed(() => licenceWarnings(dossierKnown.value))

const limits = computed(() => state.backend?.limits)
const providers = computed(() => state.backend?.providers ?? [])
const selected = computed(() => providers.value.find(p => p.name === state.compose.provider))
const canSubmit = computed(
  () => !!state.backend && !state.busy && !state.opening && state.compose.prompt.trim().length > 0 && !!selected.value?.enabled
    && !dossierInvalid.value,
)

function providerLabel(p: { name: string, enabled: boolean, is_ai: boolean, paid_api: boolean }) {
  const tags = [p.is_ai ? 'LLM' : 'deterministic, not AI']
  if (p.paid_api) tags.push('paid API')
  if (!p.enabled) tags.push('not enabled on server')
  return `${p.name} (${tags.join(', ')})`
}
</script>

<template>
  <section
    class="panel"
    aria-labelledby="compose-heading"
  >
    <div class="panel-head">
      <h2 id="compose-heading">
        Composition parameters
      </h2>
    </div>
    <form @submit.prevent="compose()">
      <label for="compose-prompt">Instruction</label>
      <textarea
        id="compose-prompt"
        v-model="state.compose.prompt"
        rows="5"
        :maxlength="limits?.max_prompt_chars"
        placeholder="e.g. a slow waltz for bell, or a granular noise texture"
        aria-describedby="compose-prompt-hint"
        required
      />
      <p
        id="compose-prompt-hint"
        class="hint"
      >
        Composer profile, era, meter, tuning, tempo, length and instrumentation are stated here in words
        (or written directly in MusicaScript): the API has no separate fields for them.
        <template v-if="limits">
          Up to {{ limits.max_prompt_chars }} characters.
        </template>
      </p>

      <label for="compose-provider">Provider</label>
      <select
        id="compose-provider"
        v-model="state.compose.provider"
        aria-describedby="compose-provider-hint"
      >
        <option
          v-for="p in providers"
          :key="p.name"
          :value="p.name"
          :disabled="!p.enabled"
        >
          {{ providerLabel(p) }}
        </option>
      </select>
      <p
        id="compose-provider-hint"
        class="hint"
      >
        <template v-if="selected?.name === 'rule-based'">
          rule-based is an offline template that reacts only to a few keywords (e.g. waltz, 3/4, granular, noise).
        </template>
        LLM providers are enabled only server-side with <code>musica serve --allow-provider NAME</code>.
      </p>

      <div class="field-row">
        <div>
          <label for="compose-iters">Max iterations</label>
          <input
            id="compose-iters"
            v-model.number="state.compose.max_iters"
            type="number"
            min="1"
            :max="limits?.max_compose_iters ?? 6"
            required
          >
        </div>
        <div>
          <label for="compose-sr">Sample rate (Hz)</label>
          <select
            id="compose-sr"
            v-model.number="state.compose.sample_rate"
          >
            <option
              v-for="sr in limits?.sample_rates ?? [48000]"
              :key="sr"
              :value="sr"
            >
              {{ sr }}
            </option>
          </select>
        </div>
      </div>

      <label for="compose-dossier">Reference dossier (optional)</label>
      <input
        id="compose-dossier"
        v-model="state.compose.dossier"
        type="text"
        list="compose-dossier-options"
        autocomplete="off"
        spellcheck="false"
        placeholder="dos-0123456789abcdef"
        maxlength="40"
        :aria-invalid="dossierInvalid ? 'true' : 'false'"
        aria-describedby="compose-dossier-hint"
        data-testid="compose-dossier"
      >
      <datalist id="compose-dossier-options">
        <option
          v-for="d in dossiers"
          :key="d.id"
          :value="d.id"
        >
          {{ dossierLabel(d) }}
        </option>
      </datalist>
      <p
        id="compose-dossier-hint"
        class="hint"
        :class="{ 'error-text': dossierInvalid }"
        data-testid="compose-dossier-hint"
      >
        <template v-if="dossierInvalid">
          Not a dossier id: expected dos- followed by 16 lowercase hex digits.
        </template>
        <template v-else-if="dossierKnown">
          {{ dossierLabel(dossierKnown) }}
        </template>
        <template v-else>
          A dossier id from the local reference store (<code>musica ref list</code>) grounds the composition in its items
          and runs the anti-copy check.
          <template v-if="dossiers.length">
            {{ dossiers.length }} in the store<template v-if="dossiersTruncated">
              (more are not listed: type their id)
            </template>.
          </template>
        </template>
      </p>
      <p
        v-if="!dossierInvalid && dossierWarnings.length"
        class="hint warning-text"
        data-testid="compose-dossier-licence-warning"
      >
        <strong>{{ dossierWarnings.join('; ') }}</strong>
      </p>

      <div class="submit">
        <button
          class="primary"
          type="submit"
          :disabled="!canSubmit"
          data-testid="compose-button"
        >
          Compose
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.submit { margin-top: 12px; display: flex; justify-content: flex-end; }
</style>
