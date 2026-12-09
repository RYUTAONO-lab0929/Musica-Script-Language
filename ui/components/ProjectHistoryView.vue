<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useApi, useNav } from '~/composables/useApi'
import { useStudio } from '~/composables/useStudio'
import { formatBytes, formatTime, formatValue } from '~/lib/format'
import { historyQuery, pageInfo, PAGE_SIZE } from '~/lib/history'
import { createLoader } from '~/lib/loader'
import { toHash } from '~/lib/navigation'
import type { JobKind, JobStatus } from '~/lib/types'

const api = useApi()
const nav = useNav()
const { state: studio, openHistoryItem } = useStudio()

const STATUSES: JobStatus[] = ['completed', 'failed', 'cancelled', 'timed_out', 'interrupted', 'expired', 'running', 'queued']
const status = ref<JobStatus | ''>('')
const kind = ref<JobKind | ''>('')
const offset = ref(0)
const page = createLoader((s: JobStatus | '', k: JobKind | '', o: number) => api.jobs(historyQuery(s, k, o)))
const info = computed(() => (page.state.data ? pageInfo(page.state.data) : null))

function reload() {
  void page.load(status.value, kind.value, offset.value)
}
watch([status, kind], () => {
  offset.value = 0
  reload()
})
watch(offset, reload)
onMounted(reload)

function duration(j: { started_at: number | null, finished_at: number | null }) {
  return j.started_at && j.finished_at ? `${(j.finished_at - j.started_at).toFixed(1)} s` : '—'
}

async function open(id: string) {
  nav.go('studio')
  await openHistoryItem(id)
}
</script>

<template>
  <div class="view">
    <section
      class="panel"
      aria-labelledby="project-history-heading"
    >
      <div class="panel-head">
        <h2 id="project-history-heading">
          Project history
        </h2>
        <button
          type="button"
          @click="reload()"
        >
          Reload
        </button>
      </div>
      <p class="hint prose">
        Every job of this and earlier server runs, newest first. Files of old jobs are removed by the
        retention limits (status “expired”); their measurements stay listed.
      </p>
      <div class="toolbar">
        <div>
          <label for="history-status">Status</label>
          <select
            id="history-status"
            v-model="status"
          >
            <option value="">
              all
            </option>
            <option
              v-for="s in STATUSES"
              :key="s"
              :value="s"
            >
              {{ s }}
            </option>
          </select>
        </div>
        <div>
          <label for="history-kind">Kind</label>
          <select
            id="history-kind"
            v-model="kind"
          >
            <option value="">
              all
            </option>
            <option value="compose">
              compose
            </option>
            <option value="render">
              render
            </option>
          </select>
        </div>
      </div>
      <p
        v-if="studio.busy"
        class="hint"
      >
        Opening a job in the Studio is disabled while a job runs.
      </p>
      <p
        v-if="page.state.error"
        class="error-text"
        role="alert"
      >
        {{ page.state.error }}
      </p>
      <p
        v-else-if="page.state.data && !page.state.data.jobs.length"
        class="empty"
      >
        No jobs match.
      </p>
      <div
        v-else-if="page.state.data"
        class="table-wrap"
      >
        <table
          class="data"
          data-testid="history-table"
        >
          <caption class="visually-hidden">
            Jobs {{ info?.from }}–{{ info?.to }} of {{ info?.total }}
          </caption>
          <thead>
            <tr>
              <th scope="col">
                Created
              </th>
              <th scope="col">
                Kind
              </th>
              <th scope="col">
                Status
              </th>
              <th scope="col">
                Provider
              </th>
              <th
                scope="col"
                class="num"
              >
                Iterations
              </th>
              <th
                scope="col"
                class="num"
              >
                Run time
              </th>
              <th
                scope="col"
                class="num"
              >
                Peak / RMS (dBFS)
              </th>
              <th
                scope="col"
                class="num"
              >
                Files
              </th>
              <th scope="col">
                <span class="visually-hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="j in page.state.data.jobs"
              :key="j.id"
              :data-testid="`history-row-${j.kind}`"
            >
              <td class="num">
                {{ formatTime(j.created_at) }}
                <br><span class="muted mono small">{{ j.id.slice(0, 8) }}</span>
              </td>
              <td>{{ j.kind }}</td>
              <td>
                <span :class="j.status === 'completed' ? 'ok-text' : j.status === 'failed' ? 'error-text' : 'muted'">{{ j.status }}</span>
                <template v-if="j.error?.message">
                  <br><span class="small error-text">{{ j.error.message }}</span>
                </template>
              </td>
              <td>{{ j.provider ?? '—' }}</td>
              <td class="num">
                {{ j.iterations ?? '—' }}<template v-if="j.max_iters">
                  / {{ j.max_iters }}
                </template>
              </td>
              <td class="num">
                {{ duration(j) }}
              </td>
              <td class="num">
                {{ formatValue(j.analysis_summary?.peak_dbfs ?? null, 1) }} / {{ formatValue(j.analysis_summary?.rms_dbfs ?? null, 1) }}
              </td>
              <td class="num">
                {{ formatBytes(j.bytes) }}
              </td>
              <td class="actions">
                <button
                  type="button"
                  :disabled="studio.busy || studio.opening || (j.status !== 'completed' && j.status !== 'failed')"
                  :aria-label="`Open ${j.kind} job ${j.id.slice(0, 8)} in the Studio`"
                  @click="open(j.id)"
                >
                  Open
                </button>
                <a
                  v-if="j.status === 'completed'"
                  :href="toHash({ view: 'analysis', param: j.id })"
                  :aria-label="`Analysis of ${j.kind} job ${j.id.slice(0, 8)}`"
                >Analysis</a>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div
        v-if="info"
        class="pager"
      >
        <button
          type="button"
          :disabled="!info.hasPrev"
          @click="offset = info.prevOffset"
        >
          Newer
        </button>
        <span
          class="muted num"
          data-testid="history-range"
        >{{ info.from }}–{{ info.to }} of {{ info.total }}</span>
        <button
          type="button"
          :disabled="!info.hasNext"
          @click="offset = info.nextOffset"
        >
          Older
        </button>
        <span class="visually-hidden">{{ PAGE_SIZE }} per page</span>
      </div>
    </section>
  </div>
</template>

<style scoped>
.small { font-size: 11px; }
.actions { white-space: nowrap; display: flex; gap: 8px; align-items: center; }
.pager { display: flex; gap: 10px; align-items: center; justify-content: flex-end; margin-top: 10px; }
</style>
