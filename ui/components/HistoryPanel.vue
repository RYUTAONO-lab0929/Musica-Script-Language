<script setup lang="ts">
import { useStudio } from '~/composables/useStudio'

const { state, openHistoryItem, refreshHistory } = useStudio()

function when(t: number) {
  return new Date(t * 1000).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'medium' })
}
</script>

<template>
  <section
    class="panel"
    aria-labelledby="history-heading"
  >
    <div class="panel-head">
      <h2 id="history-heading">
        Project history
      </h2>
      <div class="actions">
        <a
          href="#/history"
          class="all"
        >All jobs</a>
        <button
          type="button"
          @click="refreshHistory()"
        >
          Refresh
        </button>
      </div>
    </div>
    <p
      v-if="state.busy && state.history.length"
      class="hint"
      data-testid="history-busy"
    >
      Opening a past job is disabled while a job runs.
    </p>
    <p
      v-if="state.historyError"
      class="error-text"
    >
      {{ state.historyError }}
    </p>
    <p
      v-else-if="!state.history.length"
      class="empty"
    >
      No jobs yet.
    </p>
    <ul
      v-else
      class="list"
    >
      <li
        v-for="h in state.history"
        :key="h.id"
      >
        <button
          type="button"
          class="item"
          :disabled="state.busy || state.opening || (h.status !== 'completed' && h.status !== 'failed')"
          :aria-label="`Open ${h.kind} job ${h.id.slice(0, 8)}, ${h.status}, ${when(h.created_at)}`"
          @click="openHistoryItem(h.id)"
        >
          <span class="kind">{{ h.kind }}</span>
          <span :class="h.status === 'completed' ? 'ok-text' : h.status === 'failed' ? 'error-text' : 'muted'">
            {{ h.status }}
          </span>
          <span class="muted num">{{ when(h.created_at) }}</span>
        </button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.list { list-style: none; margin: 0; padding: 0; display: grid; gap: 2px; max-height: 260px; overflow: auto; }
.item {
  width: 100%; display: grid; grid-template-columns: 64px 80px 1fr; gap: 6px; text-align: left;
  border: 1px solid transparent; padding: 4px 6px; font-size: 12px;
}
.item:hover:not(:disabled) { border-color: var(--line-strong); }
.kind { font-weight: 600; }
.all { font-size: 12.5px; }
.num { font-size: 11px; text-align: right; }
</style>
