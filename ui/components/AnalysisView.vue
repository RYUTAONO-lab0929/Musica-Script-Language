<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useApi, useNav } from '~/composables/useApi'
import { analyzeShown } from '~/lib/api'
import { useStudio } from '~/composables/useStudio'
import { analyzableFiles, composeSteps, metricGroups } from '~/lib/analysis'
import { formatTime, formatValue } from '~/lib/format'
import { createLoader } from '~/lib/loader'

const props = defineProps<{ jobId: string | null }>()
const api = useApi()
const nav = useNav()
const { state: studio } = useStudio()

const jobs = createLoader(() => api.jobs({ status: ['completed'], limit: 50 }))
const job = createLoader((id: string) => api.job(id))
const file = ref<string | null>(null)

// the job shown in the Studio is the default
const selected = computed(() => props.jobId ?? studio.output?.jobId ?? null)
// the Studio's /analyze can supersede this one: retry while the same file is still shown (#170)
const analysis = createLoader((id: string, f: string | null) => analyzeShown(
  () => api.analyzeFile(id, f),
  () => selected.value === id && file.value === f,
))
const files = computed(() => (job.state.data ? analyzableFiles(job.state.data) : []))
const result = computed(() => job.state.data?.result ?? null)
const renderReport = computed(() => {
  const r = result.value?.render
  return r && typeof r === 'object' ? metricGroups(r as Record<string, unknown>, 'Render report') : []
})
const measured = computed(() => metricGroups(analysis.state.data?.analysis ?? null, 'Measurements'))
const steps = computed(() => (job.state.data?.kind === 'compose' ? composeSteps(result.value) : []))
const composeFacts = computed(() => {
  const r = result.value
  if (!r || job.state.data?.kind !== 'compose') return []
  return [
    ['Provider', r.provider],
    ['AI-generated', r.ai_generated],
    ['Audio checks met', r.ok],
    ['Iterations', r.iterations],
    ['Stop reason', r.stop_reason],
  ].filter(([, v]) => v !== undefined) as [string, unknown][]
})

watch(selected, (id) => {
  file.value = null
  if (id) void job.load(id)
  else job.reset()
}, { immediate: true })

watch([() => job.state.data, file], ([j, f]) => {
  if (j && j.id === selected.value && j.status === 'completed' && j.files?.mix) void analysis.load(j.id, f)
  else analysis.reset()
})

function pick(e: Event) {
  const id = (e.target as HTMLSelectElement).value
  nav.go('analysis', id || null)
}

onMounted(() => void jobs.load())
</script>

<template>
  <div class="view">
    <section
      class="panel"
      aria-labelledby="analysis-heading"
    >
      <div class="panel-head">
        <h2 id="analysis-heading">
          Composition analysis
        </h2>
      </div>
      <p class="hint prose">
        What the backend measured on a finished render or composition: the mix (or one stem), the
        renderer's report and, for compositions, each step of the revise loop. Values are measurements,
        not judgements of musical quality.
      </p>
      <div class="toolbar">
        <div class="job-pick">
          <label for="analysis-job">Job</label>
          <select
            id="analysis-job"
            :value="selected ?? ''"
            @change="pick"
          >
            <option value="">
              choose a completed job
            </option>
            <option
              v-if="selected && !jobs.state.data?.jobs.some(j => j.id === selected)"
              :value="selected"
            >
              {{ selected.slice(0, 8) }}
            </option>
            <option
              v-for="j in jobs.state.data?.jobs ?? []"
              :key="j.id"
              :value="j.id"
            >
              {{ j.kind }} {{ j.id.slice(0, 8) }} · {{ formatTime(j.created_at) }}
            </option>
          </select>
        </div>
        <div v-if="files.length > 1">
          <label for="analysis-file">File</label>
          <select
            id="analysis-file"
            v-model="file"
          >
            <option
              v-for="f in files"
              :key="f.label"
              :value="f.file"
            >
              {{ f.label }}
            </option>
          </select>
        </div>
      </div>
      <p
        v-if="jobs.state.error"
        class="error-text"
      >
        {{ jobs.state.error }}
      </p>
    </section>

    <p
      v-if="!selected"
      class="empty"
    >
      No job chosen. Compose or render in the Studio, or pick a completed job above.
    </p>
    <p
      v-else-if="job.state.error"
      class="error-text"
      role="alert"
    >
      {{ job.state.error }}
    </p>
    <template v-else-if="job.state.data">
      <p
        v-if="job.state.data.status !== 'completed'"
        class="error-text"
      >
        Job {{ job.state.data.id.slice(0, 8) }} is {{ job.state.data.status }}: there is nothing to analyse.
      </p>
      <section
        v-else
        class="panel"
        aria-labelledby="measured-heading"
        data-testid="analysis-results"
      >
        <div class="panel-head">
          <h2 id="measured-heading">
            {{ job.state.data.kind }} {{ job.state.data.id.slice(0, 8) }} · {{ file ?? 'mix' }}
          </h2>
          <span class="muted small">{{ formatTime(job.state.data.finished_at) }}</span>
        </div>
        <p
          v-if="analysis.state.error"
          class="error-text"
          role="alert"
        >
          {{ analysis.state.error }}
        </p>
        <p
          v-else-if="analysis.state.loading && !analysis.state.data"
          class="muted"
        >
          Measuring…
        </p>
        <template v-else-if="analysis.state.data">
          <p
            v-if="analysis.state.data.analysis_note"
            class="hint"
          >
            {{ analysis.state.data.analysis_note }}
          </p>
          <div
            v-for="g in measured"
            :key="`m-${g.key}`"
          >
            <h3>{{ g.label }}</h3>
            <dl
              class="metrics"
              :data-testid="g.key ? undefined : 'analysis-metrics'"
            >
              <div
                v-for="r in g.rows"
                :key="r.key"
              >
                <dt>{{ r.label }}</dt>
                <dd class="num">
                  {{ r.value }}<template v-if="r.unit">
                    {{ r.unit }}
                  </template>
                </dd>
              </div>
            </dl>
          </div>
        </template>

        <div
          v-for="g in renderReport"
          :key="`r-${g.key}`"
        >
          <h3>{{ g.label }}</h3>
          <dl
            class="metrics"
            :data-testid="g.key ? undefined : 'render-report'"
          >
            <div
              v-for="r in g.rows"
              :key="r.key"
            >
              <dt>{{ r.label }}</dt>
              <dd class="num">
                {{ r.value }}<template v-if="r.unit">
                  {{ r.unit }}
                </template>
              </dd>
            </div>
          </dl>
        </div>

        <template v-if="job.state.data.kind === 'compose'">
          <h3>Composition loop</h3>
          <dl class="metrics">
            <div
              v-for="[k, v] in composeFacts"
              :key="k"
            >
              <dt>{{ k }}</dt>
              <dd>{{ formatValue(v) }}</dd>
            </div>
          </dl>
          <div class="table-wrap">
            <table
              class="data"
              data-testid="compose-steps"
            >
              <caption class="visually-hidden">
                Iterations of the compose loop
              </caption>
              <thead>
                <tr>
                  <th scope="col">
                    #
                  </th>
                  <th scope="col">
                    Outcome
                  </th>
                  <th scope="col">
                    Findings
                  </th>
                  <th
                    scope="col"
                    class="num"
                  >
                    Objective deficit
                  </th>
                  <th scope="col">
                    Stop
                  </th>
                  <th
                    scope="col"
                    class="num"
                  >
                    Time
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="s in steps"
                  :key="s.iteration"
                >
                  <td class="num">
                    {{ s.iteration }}
                  </td>
                  <td>{{ s.outcome }}</td>
                  <td>{{ s.detail }}</td>
                  <td class="num">
                    {{ formatValue(s.deficit) }}
                  </td>
                  <td>{{ s.stop ?? '—' }}</td>
                  <td class="num">
                    {{ s.seconds === null ? '—' : `${s.seconds} s` }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </section>
    </template>
    <p
      v-else
      class="muted"
    >
      Loading…
    </p>
  </div>
</template>

<style scoped>
.small { font-size: 11px; }
.job-pick { min-width: 280px; }
</style>
