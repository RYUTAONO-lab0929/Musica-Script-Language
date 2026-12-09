<script setup lang="ts">
import { computed } from 'vue'
import { useStudio } from '~/composables/useStudio'
import { formatBytes, formatDuration } from '~/lib/format'

const { state, init } = useStudio()
const backend = computed(() => state.backend)
const limits = computed(() => backend.value?.limits)
const num = (k: string) => {
  const v = limits.value?.[k]
  return typeof v === 'number' ? v : null
}

// Server-side limits that apply to every render (from GET /diagnostics; not editable here).
const rows = computed(() => {
  if (!limits.value) return []
  const ttl = num('job_ttl_s')
  return [
    ['Output ceiling (peak limit)', num('output_ceiling_dbfs') === null ? '—' : `${num('output_ceiling_dbfs')} dBFS`],
    ['Longest piece', formatDuration(num('max_duration_s'))],
    ['Most events per piece', String(num('max_events') ?? '—')],
    ['Renderer wall-clock limit', formatDuration(num('renderer_wall_clock_s'))],
    ['Render job timeout', formatDuration(num('render_timeout_s'))],
    ['Compose job timeout', formatDuration(num('compose_timeout_s'))],
    ['Largest source', formatBytes(num('max_source_bytes'))],
    ['Jobs running at once', String(num('max_running_jobs') ?? '—')],
    ['Jobs kept', String(num('max_retained_jobs') ?? '—')],
    ['Job storage limit', num('max_jobs_bytes') === null ? 'no limit' : formatBytes(num('max_jobs_bytes'))],
    ['Job retention', ttl === null ? 'no limit' : `${(ttl / 86400).toFixed(ttl % 86400 ? 1 : 0)} days`],
  ] as [string, string][]
})
</script>

<template>
  <div class="view">
    <section
      class="panel"
      aria-labelledby="settings-heading"
    >
      <div class="panel-head">
        <h2 id="settings-heading">
          Rendering settings
        </h2>
      </div>
      <p
        v-if="state.backendError"
        class="error-text"
        role="alert"
      >
        {{ state.backendError }}
        <button
          type="button"
          @click="init()"
        >
          Retry
        </button>
      </p>
      <p
        v-else-if="!backend"
        class="muted"
      >
        Connecting…
      </p>
      <template v-else>
        <p class="hint prose">
          The sample rate is the only setting a render request carries; everything else about the sound
          (tempo, tuning, instruments, effects, space) is written in the MusicaScript source. These choices
          are the same ones the Studio's composition panel and editor use.
        </p>
        <div class="field-row narrow">
          <div>
            <label for="settings-render-sr">Render sample rate (Hz)</label>
            <select
              id="settings-render-sr"
              v-model.number="state.renderSampleRate"
              aria-describedby="settings-render-sr-hint"
            >
              <option
                v-for="sr in limits?.sample_rates ?? []"
                :key="sr"
                :value="sr"
              >
                {{ sr }}
              </option>
            </select>
            <p
              id="settings-render-sr-hint"
              class="hint"
            >
              Used by Render in the editor. Opening a finished job sets it to that job's rate.
            </p>
          </div>
          <div>
            <label for="settings-compose-sr">Compose sample rate (Hz)</label>
            <select
              id="settings-compose-sr"
              v-model.number="state.compose.sample_rate"
            >
              <option
                v-for="sr in limits?.sample_rates ?? []"
                :key="sr"
                :value="sr"
              >
                {{ sr }}
              </option>
            </select>
          </div>
        </div>

        <h3>Runtimes</h3>
        <ul
          class="list-plain"
          data-testid="settings-runtimes"
        >
          <li
            v-for="r in backend.runtimes ?? []"
            :key="r.name"
          >
            <span
              class="dot"
              :class="r.available ? 'ok' : ''"
              aria-hidden="true"
            />
            {{ r.name }}: {{ r.available ? 'available' : 'not available' }}
            <span
              v-if="r.name === 'standalone'"
              class="muted mono small"
            >{{ backend.versions.standalone_engine }}</span>
          </li>
        </ul>
        <p class="hint">
          The plugin runtime is used only when the source loads a plugin; see Diagnostics for plugin hosts.
        </p>

        <h3>Limits enforced by the server</h3>
        <table
          class="data limits"
          data-testid="settings-limits"
        >
          <tbody>
            <tr
              v-for="[k, v] in rows"
              :key="k"
            >
              <th scope="row">
                {{ k }}
              </th>
              <td class="num">
                {{ v }}
              </td>
            </tr>
          </tbody>
        </table>
        <p class="hint">
          Change them when starting the server (for example <code>musica serve --max-jobs-gib</code>,
          <code>--job-ttl-days</code>).
        </p>
      </template>
    </section>
  </div>
</template>

<style scoped>
.narrow { max-width: 560px; }
.limits { max-width: 560px; }
.small { font-size: 11px; }
</style>
