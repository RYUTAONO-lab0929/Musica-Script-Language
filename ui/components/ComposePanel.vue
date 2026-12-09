<script setup lang="ts">
import { computed } from 'vue'
import { useStudio } from '~/composables/useStudio'

const { state, compose } = useStudio()

const limits = computed(() => state.backend?.limits)
const providers = computed(() => state.backend?.providers ?? [])
const selected = computed(() => providers.value.find(p => p.name === state.compose.provider))
const canSubmit = computed(
  () => !!state.backend && !state.busy && !state.opening && state.compose.prompt.trim().length > 0 && !!selected.value?.enabled,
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
