<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useApi } from '~/composables/useApi'
import { useStudio } from '~/composables/useStudio'
import { ApiError } from '~/lib/api'
import {
  citationHref,
  citationText,
  citedItems,
  dossierResult,
  licenceNotes,
  licenceWarnings,
} from '~/lib/dossier'
import type { DossierItem } from '~/lib/types'

// Everything shown here is model- or source-derived data (#196): text interpolation only,
// never v-html.
const { state } = useStudio()
const api = useApi()

const view = computed(() => dossierResult(state.job))
const items = ref<DossierItem[] | null>(null)
const itemsError = ref<string | null>(null)
let seq = 0

watch(
  () => view.value?.dossierId ?? null,
  async (id) => {
    const mine = ++seq
    items.value = null
    itemsError.value = null
    if (!id) return
    try {
      const d = await api.dossier(id)
      if (mine === seq) items.value = d.items
    }
    catch (e) {
      if (mine !== seq) return
      itemsError.value = e instanceof ApiError && e.status === 404
        ? 'this dossier is no longer in the local reference store: only item ids are shown'
        : `could not load the dossier items (${e instanceof Error ? e.message : String(e)})`
    }
  },
  { immediate: true },
)

const cited = computed(() => (view.value ? citedItems(view.value.itemsCited, items.value) : []))
const ac = computed(() => view.value?.antiCopy ?? null)
const toneClass = computed(() => {
  const t = ac.value?.tone
  return t === 'pass' ? 'ok-text' : t === 'flagged' ? 'error-text' : 'warning-text'
})
const compositionWarnings = computed(() => licenceWarnings(view.value?.licence))
const compositionNotes = computed(() => licenceNotes(view.value?.licence))
const compositionLicences = computed(() => {
  const l = view.value?.licence?.licences
  return Array.isArray(l) ? l.filter((x): x is string => typeof x === 'string') : []
})

function fmt(v: number | null): string {
  return v === null ? 'n/a' : String(v)
}
</script>

<template>
  <section
    v-if="view"
    class="panel"
    aria-labelledby="dossier-heading"
    data-testid="dossier-result"
  >
    <div class="panel-head">
      <h2 id="dossier-heading">
        Dossier and anti-copy
      </h2>
    </div>
    <p class="muted mono id">
      <span class="sr-label">Dossier </span>{{ view.dossierId }}
      <template v-if="view.contentHash">
        · hash {{ view.contentHash.slice(0, 12) }}
      </template>
    </p>

    <h3 id="anti-copy-heading">
      Anti-copy check
    </h3>
    <p
      v-if="ac"
      role="status"
      class="ac-status"
      :class="toneClass"
      :data-status="ac.status"
      :data-tone="ac.tone"
      data-testid="anti-copy-status"
    >
      <strong>{{ ac.label }}</strong>
      <span
        v-if="ac.status === 'unknown' && ac.rawStatus"
        class="mono"
      > ({{ ac.rawStatus }})</span>
    </p>
    <template v-if="ac">
      <p class="muted">
        {{ ac.explanation }}
        <template v-if="ac.reason">
          Reason: {{ ac.reason }}.
        </template>
      </p>
      <p class="muted small">
        The thresholds are engineering choices for asking the composer to revise, not legal guarantees:
        passing does not mean a piece is free of infringement, and a flag does not mean it infringes.
      </p>
      <p
        v-if="ac.revisionRequested"
        class="muted"
      >
        A revision was requested once because of the overlap.
        <template v-if="ac.revisionStopped">
          It could not run: {{ ac.revisionStopped }}.
        </template>
      </p>

      <div
        v-if="ac.references.length"
        data-testid="anti-copy-references"
      >
        <p>Measured overlap per reference:</p>
        <ul>
          <li
            v-for="r in ac.references"
            :key="r.itemId"
            :class="{ 'error-text': r.flagged }"
          >
            <span class="mono">{{ r.itemId }}</span>
            <strong v-if="r.flagged"> flagged</strong>:
            melodic {{ fmt(r.melodic) }}, rhythm {{ fmt(r.rhythm) }}, longest common run {{ fmt(r.run) }}
            <template v-if="r.flags.length">
              (flags: {{ r.flags.join(', ') }})
            </template>
            <template v-if="r.notices.length">
              (notices only: {{ r.notices.join(', ') }})
            </template>
          </li>
        </ul>
      </div>

      <div
        v-if="ac.notChecked.length"
        class="warning-text"
        data-testid="anti-copy-not-checked"
      >
        <p>Not checked ({{ ac.notChecked.length }}):</p>
        <ul>
          <li
            v-for="(n, i) in ac.notChecked"
            :key="i"
          >
            <span class="mono">{{ n.itemId }}</span>: {{ n.reason }}
          </li>
        </ul>
      </div>
      <p
        v-if="ac.linesNotMeasured.length"
        class="warning-text"
      >
        Tracks too short to measure (not a pass): {{ ac.linesNotMeasured.join(', ') }}
      </p>
      <p
        v-if="ac.linesNotChecked.length"
        class="warning-text"
      >
        Tracks not checked (track cap): {{ ac.linesNotChecked.join(', ') }}
      </p>
      <div
        v-if="ac.truncated.length"
        class="warning-text"
        data-testid="anti-copy-truncated"
      >
        <p>Cut at the size caps, not fully checked:</p>
        <ul>
          <li
            v-for="(t, i) in ac.truncated"
            :key="i"
          >
            {{ t }}
          </li>
        </ul>
      </div>
    </template>

    <h3>Cited dossier items ({{ view.itemsCited.length }})</h3>
    <p
      v-if="itemsError"
      class="warning-text"
      data-testid="dossier-items-error"
    >
      {{ itemsError }}
    </p>
    <p
      v-if="!view.itemsCited.length"
      class="muted"
    >
      The composer cited no dossier items.
    </p>
    <ul
      v-else
      class="items"
      data-testid="dossier-items"
    >
      <li
        v-for="c in cited"
        :key="c.id"
      >
        <template v-if="c.item">
          <strong>{{ c.item.title || c.item.id }}</strong>
          <template v-if="c.item.composer">
            · {{ c.item.composer }}
          </template>
          <span class="muted"> ({{ c.item.kind }})</span>
          <br>
          <span class="muted">Source: {{ citationText(c.item.citation) }}</span>
          <template v-if="citationHref(c.item.citation)">
            ·
            <a
              :href="citationHref(c.item.citation) ?? undefined"
              target="_blank"
              rel="noopener noreferrer"
            >open link</a>
          </template>
          <br>
          <span class="muted">
            Licence: {{ c.item.licence.id }}<template v-if="licenceNotes(c.item.licence).length">
              ({{ licenceNotes(c.item.licence).join(', ') }})
            </template>
          </span>
          <template
            v-for="w in licenceWarnings(c.item.licence)"
            :key="w"
          >
            <br>
            <span
              class="warning-text"
              data-testid="item-licence-warning"
            ><strong>{{ w }}</strong></span>
          </template>
          <br>
          <span class="muted mono id">{{ c.item.id }}</span>
        </template>
        <template v-else>
          <span class="mono">{{ c.id }}</span>
          <span
            v-if="items"
            class="muted"
          > (not in the dossier any more)</span>
        </template>
      </li>
    </ul>
    <p
      v-if="compositionNotes.length || compositionLicences.length"
      class="muted"
      data-testid="dossier-licence"
    >
      The piece inherits from the cited items:
      {{ [...compositionLicences, ...compositionNotes].join(', ') }}
    </p>
    <div
      v-if="compositionWarnings.length"
      class="warning-text"
      data-testid="dossier-licence-warnings"
    >
      <p>Licence limits the piece inherits:</p>
      <ul>
        <li
          v-for="w in compositionWarnings"
          :key="w"
        >
          <strong>{{ w }}</strong>
        </li>
      </ul>
    </div>
    <p
      v-if="view.rejected.length"
      class="warning-text"
    >
      Rejected citations (not in the dossier): {{ view.rejected.join(', ') }}
    </p>

    <div
      v-if="view.warnings.length"
      class="warning-text"
      data-testid="dossier-warnings"
    >
      <p>Warnings ({{ view.warnings.length }}):</p>
      <ul>
        <li
          v-for="(w, i) in view.warnings"
          :key="i"
        >
          {{ w }}
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
p { margin: 4px 0; }
h3 { margin: 10px 0 4px; font-size: 13px; }
.id { font-size: 11px; word-break: break-all; }
.small { font-size: 11px; }
ul { margin: 4px 0; padding-left: 18px; }
.items li { margin-bottom: 6px; word-break: break-word; }
.sr-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
</style>
