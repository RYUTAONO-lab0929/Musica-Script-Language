<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useApi } from '~/composables/useApi'
import { useStudio } from '~/composables/useStudio'
import { formatBytes, formatValue } from '~/lib/format'
import { createLoader } from '~/lib/loader'

const api = useApi()
const { state, init } = useStudio()
const system = createLoader(() => api.systemDiagnostics())
const backend = computed(() => state.backend)
const sys = computed(() => system.state.data)
const limits = computed(() => Object.entries(backend.value?.limits ?? {}))
// the Python version is already listed under versions
const platformRows = computed(() => Object.fromEntries(Object.entries(sys.value?.platform ?? {}).filter(([k]) => k !== 'python')))

async function refresh() {
  await init()
  await system.load()
}

onMounted(() => void system.load())
</script>

<template>
  <div class="view">
    <section
      class="panel"
      aria-labelledby="diagnostics-heading"
    >
      <div class="panel-head">
        <h2 id="diagnostics-heading">
          System diagnostics
        </h2>
        <button
          type="button"
          @click="refresh()"
        >
          Check again
        </button>
      </div>
      <p class="hint prose">
        What the running backend detects on this machine right now. Nothing here is assumed: a runtime,
        plugin host or tool is “available” only if the server found it.
      </p>
      <p
        v-if="state.backendError"
        class="error-text"
        role="alert"
      >
        {{ state.backendError }}
      </p>
      <p
        v-if="system.state.error"
        class="error-text"
        role="alert"
      >
        {{ system.state.error }}
      </p>
    </section>

    <div class="grid">
      <section
        v-if="backend"
        class="panel"
        aria-labelledby="diag-versions"
      >
        <h2 id="diag-versions">
          Versions
        </h2>
        <table
          class="data"
          data-testid="diag-versions"
        >
          <tbody>
            <tr>
              <th scope="row">
                API
              </th>
              <td class="mono">
                {{ backend.api_version }}
              </td>
            </tr>
            <tr
              v-for="(v, k) in backend.versions"
              :key="k"
            >
              <th scope="row">
                {{ k }}
              </th>
              <td class="mono">
                {{ v ?? 'not installed' }}
              </td>
            </tr>
            <template v-if="sys">
              <tr
                v-for="(v, k) in platformRows"
                :key="`p-${k}`"
              >
                <th scope="row">
                  {{ k }}
                </th>
                <td class="mono">
                  {{ v }}
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </section>

      <section
        v-if="backend"
        class="panel"
        aria-labelledby="diag-runtimes"
      >
        <h2 id="diag-runtimes">
          Runtimes, plugin hosts and tools
        </h2>
        <ul
          class="list-plain checks"
          data-testid="diag-runtimes"
        >
          <li
            v-for="r in backend.runtimes ?? []"
            :key="`r-${r.name}`"
          >
            <span
              class="dot"
              :class="r.available ? 'ok' : ''"
              aria-hidden="true"
            />
            runtime <strong>{{ r.name }}</strong>: {{ r.available ? 'available' : 'not available' }}
          </li>
          <template v-if="sys">
            <li
              v-for="h in sys.plugin_hosts"
              :key="`h-${h.name}`"
            >
              <span
                class="dot"
                :class="h.available ? 'ok' : ''"
                aria-hidden="true"
              />
              plugin host <strong>{{ h.name }}</strong> ({{ h.formats.join(', ') }}):
              {{ h.available ? 'installed' : 'not installed' }}
            </li>
            <li
              v-for="t in sys.tools"
              :key="`t-${t.name}`"
            >
              <span
                class="dot"
                :class="t.available ? 'ok' : ''"
                aria-hidden="true"
              />
              <strong>{{ t.name }}</strong> — {{ t.purpose }}:
              {{ t.available ? `found${t.found && t.found !== t.name ? ` (${t.found})` : ''}` : 'not found on PATH' }}
            </li>
          </template>
        </ul>
        <h3>Composition providers</h3>
        <ul class="list-plain checks">
          <li
            v-for="p in backend.providers"
            :key="p.name"
          >
            <span
              class="dot"
              :class="p.enabled && p.available ? 'ok' : ''"
              aria-hidden="true"
            />
            <strong>{{ p.name }}</strong>:
            {{ p.available ? 'available' : 'not available' }},
            {{ p.enabled ? 'enabled' : 'not enabled on this server' }}<template v-if="p.paid_api">
              (paid API)
            </template>
          </li>
        </ul>
      </section>

      <section
        v-if="sys"
        class="panel"
        aria-labelledby="diag-storage"
      >
        <h2 id="diag-storage">
          Storage and local data
        </h2>
        <dl
          class="metrics"
          data-testid="diag-storage"
        >
          <div>
            <dt>Job files</dt>
            <dd class="num">
              {{ formatBytes(sys.storage.jobs_bytes) }}
              <span class="muted">/ {{ sys.storage.max_jobs_bytes === null ? 'no limit' : formatBytes(sys.storage.max_jobs_bytes) }}</span>
            </dd>
          </div>
          <div>
            <dt>Disk free</dt>
            <dd class="num">
              {{ formatBytes(sys.storage.disk_free_bytes) }}
              <span class="muted">of {{ formatBytes(sys.storage.disk_total_bytes) }}</span>
            </dd>
          </div>
          <div>
            <dt>New jobs need free</dt>
            <dd class="num">
              {{ formatBytes(sys.storage.min_free_bytes) }}
            </dd>
          </div>
          <div>
            <dt>Asset registry</dt>
            <dd>{{ sys.assets.present ? `${sys.assets.total} assets` : 'not created' }}</dd>
          </div>
          <div>
            <dt>Knowledge profiles</dt>
            <dd class="num">
              {{ sys.knowledge.profiles }} · {{ sys.knowledge.sources }} sources
            </dd>
          </div>
          <div>
            <dt>Profile validation</dt>
            <dd :class="sys.knowledge.errors ? 'error-text' : 'ok-text'">
              {{ sys.knowledge.errors }} errors, {{ sys.knowledge.warnings }} warnings
            </dd>
          </div>
          <div>
            <dt>Evidence reports</dt>
            <dd class="num">
              {{ sys.knowledge.evidence_reports }}
            </dd>
          </div>
        </dl>
        <p
          v-if="sys.storage.low_disk"
          class="error-text"
          role="alert"
        >
          Low disk space: new jobs are refused until more than {{ formatBytes(sys.storage.min_free_bytes) }} is free.
        </p>
        <h3>Registered assets by kind</h3>
        <p class="tags">
          <span
            v-for="(n, k) in sys.assets.by_kind"
            :key="k"
            class="tag"
          >{{ k }}: {{ n }}</span>
        </p>
      </section>

      <section
        v-if="sys"
        class="panel"
        aria-labelledby="diag-deps"
      >
        <h2 id="diag-deps">
          Dependencies
        </h2>
        <table
          class="data"
          data-testid="diag-deps"
        >
          <thead>
            <tr>
              <th scope="col">
                Package
              </th>
              <th scope="col">
                Version
              </th>
              <th scope="col">
                Role
              </th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="d in sys.dependencies.core"
              :key="d.name"
            >
              <td>{{ d.name }}</td>
              <td class="mono">
                {{ d.version ?? 'missing' }}
              </td>
              <td class="muted">
                core
              </td>
            </tr>
            <tr
              v-for="d in sys.dependencies.optional"
              :key="d.name"
            >
              <td>{{ d.name }}</td>
              <td class="mono">
                {{ d.version ?? 'not installed' }}
              </td>
              <td class="muted">
                optional <code>[{{ d.extra }}]</code>: {{ d.purpose }}
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <section
        v-if="backend"
        class="panel"
        aria-labelledby="diag-limits"
      >
        <h2 id="diag-limits">
          Limits
        </h2>
        <table class="data">
          <tbody>
            <tr
              v-for="[k, v] in limits"
              :key="k"
            >
              <th
                scope="row"
                class="mono"
              >
                {{ k }}
              </th>
              <td class="num">
                {{ formatValue(v) }}
              </td>
            </tr>
          </tbody>
        </table>
      </section>
    </div>
  </div>
</template>

<style scoped>
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: 12px; align-items: start; }
.checks { display: grid; gap: 4px; font-size: 13px; }
.checks .dot { margin-right: 4px; }
h2 { margin-bottom: 8px; }
</style>
