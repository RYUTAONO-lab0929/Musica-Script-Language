<script setup lang="ts">
import { computed } from 'vue'
import { useStudio } from '~/composables/useStudio'
import { isFinal } from '~/lib/api'
import { renderWarnings } from '~/lib/studio'

const { state, cancel } = useStudio()

const job = computed(() => state.job)
const running = computed(() => !!job.value && !isFinal(job.value))
const progressText = computed(() => {
  const j = job.value
  if (!j) return ''
  const p = j.progress
  if (j.kind === 'compose' && p?.max_iters) return `iteration ${p.iteration ?? 0} / ${p.max_iters}`
  return p?.stage && p.stage !== j.status ? p.stage : ''
})
const warnings = computed(() => renderWarnings(job.value))
const dotClass = computed(() => {
  const s = job.value?.status
  if (!s) return ''
  if (s === 'completed') return 'ok'
  if (isFinal({ status: s })) return 'err'
  return 'run'
})
</script>

<template>
  <section
    class="panel"
    aria-labelledby="job-heading"
  >
    <div class="panel-head">
      <h2 id="job-heading">
        Job
      </h2>
      <button
        v-if="running"
        type="button"
        @click="cancel()"
      >
        Cancel
      </button>
    </div>
    <div
      role="status"
      aria-live="polite"
      data-testid="job-status"
    >
      <p
        v-if="!job"
        class="empty"
      >
        No job yet.
      </p>
      <template v-else>
        <p class="status">
          <span
            class="dot"
            :class="dotClass"
            aria-hidden="true"
          />
          <strong>{{ job.kind }}</strong>
          <span data-testid="job-state">{{ job.status }}</span>
          <span class="muted">{{ progressText }}</span>
        </p>
        <p class="muted mono id">
          {{ job.id }}
        </p>
      </template>
      <div
        v-if="warnings.length"
        class="warning-text"
        data-testid="render-warnings"
      >
        <p>Render warnings ({{ warnings.length }}):</p>
        <ul>
          <li
            v-for="(w, i) in warnings"
            :key="i"
          >
            {{ w }}
          </li>
        </ul>
      </div>
      <p
        v-if="state.jobError"
        class="error-text"
        data-testid="job-error"
      >
        {{ state.jobError }}
      </p>
      <p
        v-if="state.notice"
        class="muted"
      >
        {{ state.notice }}
      </p>
      <p
        v-if="state.output?.kind === 'compose' && state.output.composeOk === false"
        class="warning-text"
      >
        The compose loop stopped at its iteration limit with audio-check findings; the last rendered version is shown.
      </p>
    </div>
  </section>
</template>

<style scoped>
p { margin: 4px 0; }
.id { font-size: 11px; word-break: break-all; }
ul { margin: 4px 0; padding-left: 18px; }
</style>
