<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useApi } from '~/composables/useApi'
import { flattenData } from '~/lib/library'
import { createLoader } from '~/lib/loader'
import { toHash } from '~/lib/navigation'

const props = defineProps<{ assetId: string | null }>()
const api = useApi()

const q = ref('')
const kind = ref('')
const list = createLoader((query: string, k: string) => api.assets(query, k || null))
const detail = createLoader((id: string) => api.asset(id))
const system = createLoader(() => api.systemDiagnostics())

// asset kinds as the backend reports them (registry counts per kind)
const kinds = computed(() => Object.keys(system.state.data?.assets.by_kind ?? {}))
const meta = computed(() => flattenData(detail.state.data?.meta ?? {}, 200).rows)

let timer: ReturnType<typeof setTimeout> | null = null
watch([q, kind], () => {
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => void list.load(q.value, kind.value), 200)
})
watch(() => props.assetId, (id) => {
  if (id) void detail.load(id)
  else detail.reset()
}, { immediate: true })

onMounted(() => {
  void list.load('', '')
  void system.load()
})
</script>

<template>
  <div class="view">
    <div class="split">
      <section
        class="panel"
        aria-labelledby="assets-heading"
      >
        <div class="panel-head">
          <h2 id="assets-heading">
            Audio asset browser
          </h2>
          <span
            v-if="list.state.data"
            class="muted small"
            data-testid="assets-total"
          >{{ list.state.data.total }} found</span>
        </div>
        <p class="hint">
          The local registry (<code>musica assets scan</code>). Only stable ids and public metadata are
          shown here: file locations stay on this machine.
        </p>
        <div class="toolbar">
          <div>
            <label for="assets-q">Search name</label>
            <input
              id="assets-q"
              v-model="q"
              type="search"
              maxlength="200"
            >
          </div>
          <div>
            <label for="assets-kind">Kind</label>
            <select
              id="assets-kind"
              v-model="kind"
            >
              <option value="">
                all
              </option>
              <option
                v-for="k in kinds"
                :key="k"
                :value="k"
              >
                {{ k }}
              </option>
            </select>
          </div>
        </div>
        <p
          v-if="list.state.error"
          class="error-text"
          role="alert"
        >
          {{ list.state.error }}
        </p>
        <p
          v-else-if="list.state.data && !list.state.data.assets.length"
          class="empty"
          data-testid="assets-empty"
        >
          <template v-if="system.state.data && !system.state.data.assets.present">
            No local asset registry yet. List roots in <code>~/.musicascript/config.toml</code> and run
            <code>musica assets scan</code>.
          </template>
          <template v-else>
            No asset matches.
          </template>
        </p>
        <ul
          v-else-if="list.state.data"
          class="list-plain assets"
          aria-label="Assets"
          data-testid="asset-list"
        >
          <li
            v-for="a in list.state.data.assets"
            :key="a.id"
          >
            <a
              class="pick"
              :href="toHash({ view: 'assets', param: a.id })"
              :aria-current="a.id === assetId ? 'true' : undefined"
            >
              <span class="name">{{ a.name }}</span>
              <span class="muted small">{{ a.kind }} · <span class="mono">{{ a.id }}</span></span>
            </a>
          </li>
        </ul>
        <p
          v-if="list.state.data && list.state.data.total > list.state.data.assets.length"
          class="hint"
        >
          Showing the first {{ list.state.data.assets.length }}; refine the search to see others.
        </p>
      </section>

      <section
        class="panel"
        aria-labelledby="asset-heading"
      >
        <h2
          id="asset-heading"
          class="detail-head"
        >
          {{ detail.state.data?.name ?? 'Asset' }}
        </h2>
        <p
          v-if="!assetId"
          class="empty"
        >
          Choose an asset to see its metadata.
        </p>
        <p
          v-else-if="detail.state.error"
          class="error-text"
          role="alert"
        >
          {{ detail.state.error }}
        </p>
        <template v-else-if="detail.state.data">
          <dl
            class="metrics"
            data-testid="asset-detail"
          >
            <div>
              <dt>Id</dt>
              <dd class="mono">
                {{ detail.state.data.id }}
              </dd>
            </div>
            <div>
              <dt>Kind</dt>
              <dd>{{ detail.state.data.kind }}</dd>
            </div>
          </dl>
          <h3>Metadata</h3>
          <p
            v-if="!meta.length"
            class="muted"
          >
            None recorded.
          </p>
          <table
            v-else
            class="data"
          >
            <tbody>
              <tr
                v-for="r in meta"
                :key="r.path"
              >
                <th
                  scope="row"
                  class="mono"
                >
                  {{ r.path }}
                </th>
                <td>{{ r.value }}</td>
              </tr>
            </tbody>
          </table>
          <h3>Parameters</h3>
          <p
            v-if="!detail.state.data.parameters.length"
            class="muted small"
          >
            None reported. Parameters appear only after a real plugin host has enumerated them
            (<code>musica plugins</code>); they are never invented.
          </p>
          <div
            v-else
            class="table-wrap"
          >
            <table class="data">
              <tbody>
                <tr
                  v-for="(p, i) in detail.state.data.parameters"
                  :key="i"
                >
                  <td class="mono small">
                    {{ JSON.stringify(p) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
        <p
          v-else
          class="muted"
        >
          Loading…
        </p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 11px; }
.assets { margin-top: 10px; display: grid; gap: 2px; max-height: 60vh; overflow: auto; }
.pick { display: grid; }
.name { font-weight: 600; overflow-wrap: anywhere; }
.detail-head { margin-bottom: 8px; }
</style>
