<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useStudio } from '~/composables/useStudio'
import { formatHz, frequencyTicks, spectrogramPixels } from '~/lib/spectrogram'

const { state, retrySpectrogram } = useStudio()
const canvas = ref<HTMLCanvasElement | null>(null)
const heading = ref<HTMLElement | null>(null)
const RANGE_DB = 90

const retrying = computed(() => !!state.output && state.retryingFor === state.output)

/** Park keyboard focus on the heading before the request starts: the button is disabled while it
 *  runs and vanishes when it succeeds, and either would drop focus to <body> (#178). */
function onRetry() {
  heading.value?.focus()
  void retrySpectrogram()
}

const spec = computed(() => state.output?.spectrogram ?? null)
const duration = computed(() => {
  const s = spec.value
  const fromSummary = state.output?.summary?.duration_s
  if (typeof fromSummary === 'number') return fromSummary
  return s?.frame_times_s.length ? s.frame_times_s[s.frame_times_s.length - 1]! : 0
})
const fTicks = computed(() => (spec.value ? frequencyTicks(spec.value.band_edges_hz) : []))
const playFrac = computed(() => (duration.value > 0 ? Math.min(1, state.playhead / duration.value) : 0))

watch(spec, async (s) => {
  await nextTick()
  const el = canvas.value
  if (!s || !el) return
  const { width, height, data } = spectrogramPixels(s, RANGE_DB)
  if (!width || !height) return
  el.width = width
  el.height = height
  el.getContext('2d')?.putImageData(new ImageData(data, width, height), 0, 0)
}, { immediate: true })
</script>

<template>
  <section
    class="panel"
    aria-labelledby="spectrogram-heading"
  >
    <div class="panel-head">
      <h2
        id="spectrogram-heading"
        ref="heading"
        tabindex="-1"
      >
        Spectrogram
      </h2>
      <span
        v-if="spec"
        class="muted small"
      >{{ spec.db.length }} × {{ spec.band_edges_hz.length - 1 }} log bands · top {{ RANGE_DB }} dB</span>
    </div>
    <!-- always rendered, so assistive technology is already watching it when "Retrying…" appears -->
    <p
      class="status-line muted"
      role="status"
      data-testid="spectrogram-status"
    >
      {{ retrying ? 'Retrying…' : '' }}
    </p>
    <!-- aria-busy sits on this row only: it must never be on an ancestor of the status line above,
         or screen readers may hold back "Retrying…" until it stops being busy -->
    <div
      v-if="state.output?.spectrogramError"
      class="error-row"
      data-testid="spectrogram-error-row"
      :aria-busy="retrying ? 'true' : undefined"
    >
      <!-- left out while retrying: a failed retry inserts it again, so role=alert is announced
           even when the text equals the previous error (#181) -->
      <p
        v-if="!retrying"
        class="error-text"
        role="alert"
        data-testid="spectrogram-error"
      >
        {{ state.output.spectrogramError }}
      </p>
      <button
        type="button"
        data-testid="spectrogram-retry"
        :disabled="retrying"
        @click="onRetry"
      >
        Retry spectrogram
      </button>
    </div>
    <p
      v-else-if="!spec"
      class="empty"
    >
      {{ state.output?.mixUrl ? 'Analysing…' : 'The spectrogram of the rendered mix appears here.' }}
    </p>
    <figure
      v-else
      class="figure"
    >
      <div class="plot">
        <div
          class="yaxis"
          aria-hidden="true"
        >
          <span
            v-for="t in fTicks"
            :key="t.hz"
            :style="{ bottom: `${t.frac * 100}%` }"
          >{{ formatHz(t.hz) }}</span>
        </div>
        <div class="canvas-wrap">
          <canvas
            ref="canvas"
            role="img"
            :aria-label="`Spectrogram of the mix, ${duration.toFixed(1)} s, ${Math.round(spec.band_edges_hz[0] ?? 0)} Hz to ${Math.round(spec.band_edges_hz[spec.band_edges_hz.length - 1] ?? 0)} Hz`"
            data-testid="spectrogram"
          />
          <div
            class="playhead"
            :style="{ left: `${playFrac * 100}%` }"
            aria-hidden="true"
          />
        </div>
      </div>
      <figcaption class="muted small">
        Computed by the backend (<code>POST /analyze</code>): {{ spec.method }}. Frequency axis logarithmic (Hz).
      </figcaption>
    </figure>
  </section>
</template>

<style scoped>
.small { font-size: 11px; }
.status-line { margin: 0; }
.status-line:not(:empty) { margin: 0 0 6px; }
.error-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.error-row p { margin: 0; }
.figure { margin: 0; }
.plot { display: grid; grid-template-columns: 36px 1fr; height: 220px; }
.yaxis { position: relative; font: 10px var(--mono); color: var(--muted); }
.yaxis span { position: absolute; right: 4px; transform: translateY(50%); }
.canvas-wrap { position: relative; border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden; }
canvas { width: 100%; height: 100%; display: block; image-rendering: auto; }
.playhead { position: absolute; top: 0; bottom: 0; width: 1px; background: #fff; mix-blend-mode: difference; }
figcaption { margin-top: 6px; }
</style>
