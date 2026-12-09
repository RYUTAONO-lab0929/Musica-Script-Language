<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useApi } from '~/composables/useApi'
import { createLoader } from '~/lib/loader'
import { toHash } from '~/lib/navigation'

const props = defineProps<{ profileId: string | null }>()
const api = useApi()

const q = ref('')
const kind = ref('')
const list = createLoader((query: string, k: string) => api.profiles(query, k || null))
const detail = createLoader((id: string) => api.profile(id))
const reports = createLoader(() => api.evidenceList())

let searchTimer: ReturnType<typeof setTimeout> | null = null
watch([q, kind], () => {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => void list.load(q.value, kind.value), 200)
})

watch(() => props.profileId, (id) => {
  if (id) void detail.load(id)
  else detail.reset()
}, { immediate: true })

onMounted(() => {
  void list.load('', '')
  void reports.load()
})

const KINDS = ['composer', 'period', 'work-group', 'culture']
</script>

<template>
  <div class="view">
    <div class="split">
      <section
        class="panel"
        aria-labelledby="library-heading"
      >
        <div class="panel-head">
          <h2 id="library-heading">
            Composer library
          </h2>
          <span
            v-if="list.state.data"
            class="muted small"
            data-testid="library-catalog"
          >
            {{ list.state.data.catalog.profiles }} profiles · {{ list.state.data.catalog.sources }} sources
          </span>
        </div>
        <div class="toolbar">
          <div>
            <label for="library-q">Search</label>
            <input
              id="library-q"
              v-model="q"
              type="search"
              maxlength="200"
              placeholder="name, id, style tag"
            >
          </div>
          <div>
            <label for="library-kind">Kind</label>
            <select
              id="library-kind"
              v-model="kind"
            >
              <option value="">
                all
              </option>
              <option
                v-for="k in KINDS"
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
          v-else-if="list.state.data && !list.state.data.profiles.length"
          class="empty"
        >
          No profile matches.
        </p>
        <ul
          v-else-if="list.state.data"
          class="list-plain profiles"
          aria-label="Profiles"
          data-testid="profile-list"
        >
          <li
            v-for="p in list.state.data.profiles"
            :key="p.id"
          >
            <a
              class="pick"
              :href="toHash({ view: 'library', param: p.id })"
              :aria-current="p.id === profileId ? 'true' : undefined"
            >
              <span class="name">{{ p.name }}</span>
              <span class="muted mono small">{{ p.id }}</span>
              <span class="muted small">
                {{ p.kind }} · {{ p.claims }} claims · {{ p.sources }} sources<template v-if="p.measured"> · measured data</template>
              </span>
            </a>
          </li>
        </ul>
        <p
          v-else
          class="muted"
        >
          Loading…
        </p>

        <h3>Evidence reports</h3>
        <p
          v-if="reports.state.error"
          class="error-text"
        >
          {{ reports.state.error }}
        </p>
        <p
          v-else-if="reports.state.data && !reports.state.data.available"
          class="hint"
        >
          Evidence reports (docs/evidence) are served only when the API runs from a source checkout.
        </p>
        <ul
          v-else-if="reports.state.data"
          class="list-plain"
          data-testid="evidence-list"
        >
          <li
            v-for="r in reports.state.data.reports"
            :key="r.id"
          >
            <EvidenceReportItem :info="r" />
          </li>
        </ul>
      </section>

      <section
        class="panel"
        aria-labelledby="profile-heading"
        aria-live="polite"
      >
        <h2
          v-if="!profileId"
          id="profile-heading"
        >
          Profile
        </h2>
        <p
          v-if="!profileId"
          class="empty"
        >
          Choose a profile to see its claims, sources and analysis evidence.
        </p>
        <template v-else>
          <p
            v-if="detail.state.error"
            class="error-text"
            role="alert"
          >
            <span id="profile-heading">{{ profileId }}</span>: {{ detail.state.error }}
          </p>
          <ProfileDetail
            v-else-if="detail.state.data && detail.state.data.id === profileId"
            :detail="detail.state.data"
            :reports="reports.state.data?.reports ?? []"
            heading-id="profile-heading"
          />
          <p
            v-else
            id="profile-heading"
            class="muted"
          >
            Loading {{ profileId }}…
          </p>
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.small { font-size: 11px; }
.profiles { margin-top: 10px; display: grid; gap: 2px; max-height: 60vh; overflow: auto; }
.pick { display: grid; gap: 1px; }
.name { font-weight: 600; }
</style>
