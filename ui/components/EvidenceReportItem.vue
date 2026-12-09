<script setup lang="ts">
import { useApi } from '~/composables/useApi'
import { createLoader } from '~/lib/loader'
import type { EvidenceReportInfo } from '~/lib/types-library'

const props = defineProps<{ info: EvidenceReportInfo }>()
const api = useApi()
const report = createLoader((id: string) => api.evidence(id))

function onToggle(e: Event) {
  if ((e.target as HTMLDetailsElement).open && !report.state.data) void report.load(props.info.id)
}
</script>

<template>
  <details
    class="report-item"
    :data-testid="`evidence-${info.id}`"
    @toggle="onToggle"
  >
    <summary>
      {{ info.title }}
      <span class="muted small">({{ info.id }}.md)</span>
    </summary>
    <p
      v-if="report.state.error"
      class="error-text"
    >
      {{ report.state.error }}
    </p>
    <!-- shown as plain text: the report is never interpreted as HTML -->
    <pre
      v-else-if="report.state.data"
      class="report"
    >{{ report.state.data.text }}</pre>
    <p
      v-else
      class="muted"
    >
      Loading…
    </p>
  </details>
</template>

<style scoped>
.report-item { font-size: 12.5px; margin: 4px 0; }
.small { font-size: 11px; }
summary { cursor: pointer; }
</style>
