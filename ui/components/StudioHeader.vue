<script setup lang="ts">
import { computed } from 'vue'
import { useStudio } from '~/composables/useStudio'

const { state, init } = useStudio()
const versions = computed(() => state.backend?.versions ?? {})
</script>

<template>
  <header class="header">
    <h1>MusicaScript <span class="muted">Studio</span></h1>
    <div
      class="status"
      role="status"
      aria-live="polite"
      data-testid="backend-status"
    >
      <template v-if="state.backend">
        <span
          class="dot ok"
          aria-hidden="true"
        />
        <span>API {{ state.backend.api_version }}</span>
        <span class="muted mono">IR {{ versions.music_ir_schema }} · {{ versions.standalone_engine }}</span>
      </template>
      <template v-else-if="state.backendError">
        <span
          class="dot err"
          aria-hidden="true"
        />
        <span class="error-text">{{ state.backendError }}</span>
        <button
          type="button"
          @click="init()"
        >
          Retry
        </button>
      </template>
      <template v-else>
        <span
          class="dot"
          aria-hidden="true"
        /> Connecting…
      </template>
    </div>
  </header>
</template>

<style scoped>
.header {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  padding: 10px 16px; border-bottom: 1px solid var(--line); background: var(--panel);
}
h1 { font-size: 15px; }
</style>
