<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useStudio } from '~/composables/useStudio'

const { state } = useStudio()
const audio = ref<HTMLAudioElement | null>(null)
const loadError = ref<string | null>(null)

const out = computed(() => state.output)

// Measured by the backend (`musicascript.analysis.analyze`) on the rendered mix.
const METRICS: [key: string, label: string, unit: string, digits: number][] = [
  ['duration_s', 'Duration', 's', 2],
  ['sample_rate', 'Sample rate', 'Hz', 0],
  ['channels', 'Channels', '', 0],
  ['peak_dbfs', 'Peak', 'dBFS', 1],
  ['true_peak_dbfs', 'True peak', 'dBTP', 1],
  ['rms_dbfs', 'RMS', 'dBFS', 1],
  ['crest_factor_db', 'Crest factor', 'dB', 1],
  ['dynamic_range_db', 'Dynamic range', 'dB', 1],
  ['silence_ratio', 'Silence', '%', 1],
  ['spectral_centroid_hz', 'Spectral centroid', 'Hz', 0],
  ['onset_count', 'Onsets', '', 0],
]

const metrics = computed(() => {
  const s = out.value?.summary
  if (!s) return []
  return METRICS.filter(([k]) => typeof s[k] === 'number').map(([k, label, unit, digits]) => {
    let v = s[k] as number
    if (k === 'silence_ratio') v *= 100
    return { key: k, label, value: `${v.toFixed(digits)}${unit ? ` ${unit}` : ''}` }
  })
})

watch(() => out.value?.mixUrl, () => {
  loadError.value = null
})

function onTime() {
  if (audio.value) state.playhead = audio.value.currentTime
}
function onError() {
  loadError.value = 'the audio file could not be loaded'
}
</script>

<template>
  <section
    class="panel"
    aria-labelledby="preview-heading"
  >
    <div class="panel-head">
      <h2 id="preview-heading">
        Audio preview
      </h2>
      <span
        v-if="out"
        class="muted mono small"
      >
        {{ out.kind }} {{ out.jobId.slice(0, 8) }}
        <template v-if="out.aiGenerated === false"> · not AI-generated</template>
        · <a
          :href="`#/analysis/${out.jobId}`"
          data-testid="preview-analysis-link"
        >full analysis</a>
      </span>
    </div>
    <p
      v-if="!out?.mixUrl"
      class="empty"
    >
      Compose or render to hear the result.
    </p>
    <template v-else>
      <audio
        :key="out.mixUrl"
        ref="audio"
        :src="out.mixUrl"
        controls
        preload="metadata"
        aria-label="Rendered mix"
        data-testid="audio"
        @timeupdate="onTime"
        @seeked="onTime"
        @error="onError"
      />
      <p
        v-if="loadError"
        class="error-text"
      >
        {{ loadError }}
      </p>
      <dl
        class="metrics"
        aria-label="Mix measurements"
      >
        <div
          v-for="m in metrics"
          :key="m.key"
        >
          <dt>{{ m.label }}</dt>
          <dd class="num">
            {{ m.value }}
          </dd>
        </div>
      </dl>
      <details
        v-if="out.stems.length"
        class="stems"
      >
        <summary>Stems ({{ out.stems.length }})</summary>
        <ul>
          <li
            v-for="s in out.stems"
            :key="s.name"
          >
            <!-- no `download` attribute: browsers ignore it for the cross-origin API (:8765) -->
            <a
              :href="s.url"
              data-testid="stem-link"
            >{{ s.name }}.wav</a>
          </li>
        </ul>
      </details>
    </template>
  </section>
</template>

<style scoped>
audio { width: 100%; }
.small { font-size: 11px; }
.stems { margin-top: 10px; font-size: 12.5px; }
.stems ul { margin: 6px 0 0; padding-left: 18px; }
a { color: var(--accent); }
</style>
