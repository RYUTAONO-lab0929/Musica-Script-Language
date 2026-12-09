<script setup lang="ts">
import { computed } from 'vue'
import { claimsByDimension, flattenData } from '~/lib/library'
import { formatValue } from '~/lib/format'
import { toHash } from '~/lib/navigation'
import type { EvidenceReportInfo, ProfileDetail } from '~/lib/types-library'

const props = defineProps<{ detail: ProfileDetail, headingId: string, reports: EvidenceReportInfo[] }>()

const d = computed(() => props.detail)
const groups = computed(() => claimsByDimension(d.value))
const period = computed(() => d.value.scope.period)
const evidence = computed(() =>
  d.value.evidence.map(e => ({ ...e, table: e.data === undefined ? null : flattenData(e.data, 400) })),
)
const inputRows = (input: Record<string, unknown> | null | undefined) => flattenData(input ?? {}, 60).rows
const relatedReports = computed(() => props.reports.filter(r => d.value.reports.includes(r.id)))

function anchor(sourceId: string) {
  return `src-${d.value.id}-${sourceId}`.replace(/[^A-Za-z0-9_-]/g, '-')
}

/** In-page jump to a source row (a `#id` link would change the screen: the hash is the route). */
function showSource(sourceId: string) {
  const row = document.getElementById(anchor(sourceId))
  if (!row) return
  row.scrollIntoView({ block: 'center' })
  row.focus()
}
</script>

<template>
  <article
    class="profile"
    data-testid="profile-detail"
  >
    <header>
      <h2 :id="headingId">
        {{ d.name }}
      </h2>
      <p class="muted mono small">
        {{ d.id }} · {{ d.kind }} · {{ d.origin.kind }}:{{ d.origin.name }} · {{ d.file }}
      </p>
      <p
        v-if="d.summary"
        class="prose"
      >
        {{ d.summary }}
      </p>
      <dl class="metrics">
        <div v-if="period">
          <dt>Period</dt>
          <dd>
            <span class="num">{{ period.start ?? '?' }}–{{ period.end ?? '?' }}</span>
            <span
              v-if="period.label"
              class="muted"
            > ({{ period.label }})</span>
          </dd>
        </div>
        <div v-if="d.parent">
          <dt>Part of</dt>
          <dd>
            <a :href="toHash({ view: 'library', param: d.parent })">{{ d.parent }}</a>
          </dd>
        </div>
        <div v-if="d.children.length">
          <dt>Work groups</dt>
          <dd>
            <template
              v-for="(c, i) in d.children"
              :key="c"
            >
              <template v-if="i">
                ,
              </template><a :href="toHash({ view: 'library', param: c })">{{ c }}</a>
            </template>
          </dd>
        </div>
        <div>
          <dt>Claims / sources</dt>
          <dd class="num">
            {{ d.claims }} / {{ d.sources.length }}
          </dd>
        </div>
      </dl>
      <p class="tags">
        <span
          v-for="t in d.scope.styles"
          :key="`s-${t}`"
          class="tag"
        >style: {{ t }}</span>
        <span
          v-for="t in d.scope.cultures"
          :key="`c-${t}`"
          class="tag"
        >culture: {{ t }}</span>
        <span
          v-for="t in d.scope.tunings"
          :key="`t-${t}`"
          class="tag"
        >tuning: {{ t }}</span>
      </p>
    </header>

    <section
      v-if="d.issues.length"
      aria-label="Validation issues"
    >
      <h3>Validation issues</h3>
      <ul>
        <li
          v-for="(i, n) in d.issues"
          :key="n"
          :class="i.level === 'error' ? 'error-text' : 'warning-text'"
        >
          {{ i.level }} {{ i.where }}: {{ i.message }}
        </li>
      </ul>
    </section>

    <section aria-labelledby="claims-heading">
      <h3 id="claims-heading">
        Features (claims by dimension)
      </h3>
      <div
        v-for="g in groups"
        :key="g.dimension"
        class="dimension"
      >
        <h4>{{ g.label }}</h4>
        <ul class="list-plain claims">
          <li
            v-for="c in g.claims"
            :key="c.id"
            class="claim"
          >
            <p class="statement">
              {{ c.statement }}
            </p>
            <p class="muted small">
              <span class="mono">{{ c.id }}</span> · {{ c.status }} · {{ c.confidence }} confidence ·
              sources:
              <template
                v-for="(s, i) in c.sources"
                :key="`${s.id}-${i}`"
              >
                <template v-if="i">
                  ;
                </template>
                <button
                  type="button"
                  class="link"
                  :aria-label="`Show source ${s.id}`"
                  @click="showSource(s.id)"
                >
                  {{ s.id }}
                </button><template v-if="s.locator">
                  ({{ s.locator }})
                </template>
              </template>
            </p>
            <p
              v-if="c.rules?.length || c.algorithms?.length"
              class="muted small"
            >
              <template v-if="c.rules?.length">
                rules: <span class="mono">{{ c.rules.map(r => `${r.rule} [${r.kind}]`).join(', ') }}</span>
              </template>
              <template v-if="c.algorithms?.length">
                · algorithms: <span class="mono">{{ c.algorithms.map(a => `${a.id} [${a.status}]`).join(', ') }}</span>
              </template>
            </p>
            <p
              v-if="c.notes"
              class="small"
            >
              {{ c.notes }}
            </p>
          </li>
        </ul>
      </div>
      <h4>Limitations</h4>
      <ul class="small">
        <li
          v-for="(l, i) in d.profile.limitations"
          :key="i"
        >
          {{ l }}
        </li>
      </ul>
    </section>

    <section aria-labelledby="sources-heading">
      <h3 id="sources-heading">
        Sources ({{ d.sources.length }})
      </h3>
      <div class="table-wrap">
        <table
          class="data"
          data-testid="profile-sources"
        >
          <thead>
            <tr>
              <th scope="col">
                Source
              </th>
              <th scope="col">
                Licence / terms
              </th>
              <th scope="col">
                Accessed
              </th>
              <th scope="col">
                Stored in repo
              </th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="s in d.sources"
              :id="anchor(s.id)"
              :key="s.id"
              :data-testid="`source-${s.id}`"
              tabindex="-1"
            >
              <td>
                <span class="title">{{ s.title }}</span>
                <span class="muted">
                  <template v-if="s.author?.length"> — {{ s.author.join(', ') }}</template>
                  <template v-if="s.year">, {{ s.year }}</template>
                  <template v-if="s.publisher">. {{ s.publisher }}</template>
                </span>
                <br>
                <span class="muted mono small">{{ s.id }} · {{ s.type }} · cited by {{ s.cited_by.join(', ') }}</span>
                <template v-if="s.url">
                  <br><a
                    :href="s.url"
                    rel="noopener noreferrer"
                    target="_blank"
                    class="small"
                  >{{ s.url }}</a>
                </template>
                <details
                  v-if="s.notes"
                  class="small"
                >
                  <summary>Access notes</summary>
                  {{ s.notes }}
                </details>
              </td>
              <td>{{ s.license }}</td>
              <td class="num nowrap">
                {{ s.retrieved }}
              </td>
              <td>{{ s.stored_in_repo ?? 'no' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section aria-labelledby="evidence-heading">
      <h3 id="evidence-heading">
        Analysis evidence
      </h3>
      <p
        v-if="!evidence.length"
        class="muted small"
        data-testid="no-measured-evidence"
      >
        No claim of this profile cites measured data: it is literature-based.
      </p>
      <div
        v-for="e in evidence"
        :key="`${e.file}:${e.key}`"
        class="evidence"
        data-testid="derived-evidence"
      >
        <h4 class="mono">
          {{ e.file }}: {{ e.key }}
        </h4>
        <p class="muted small">
          Source {{ e.source }} · supports {{ e.claims.join(', ') }}<template v-if="e.format">
            · {{ e.format }}
          </template>
        </p>
        <p
          v-if="e.error"
          class="error-text"
        >
          {{ e.error }}
        </p>
        <template v-else>
          <p
            v-if="e.generator"
            class="small"
          >
            Generated by <code>{{ formatValue(e.generator.command ?? e.generator.script) }}</code>
          </p>
          <details
            v-if="e.input"
            class="small"
          >
            <summary>Input corpus</summary>
            <table class="data">
              <tbody>
                <tr
                  v-for="r in inputRows(e.input)"
                  :key="r.path"
                >
                  <th scope="row">
                    {{ r.path }}
                  </th>
                  <td>{{ r.value }}</td>
                </tr>
              </tbody>
            </table>
          </details>
          <details
            v-if="e.method"
            class="small"
          >
            <summary>Method and its limits</summary>
            <table class="data">
              <tbody>
                <tr
                  v-for="r in flattenData(e.method, 60).rows"
                  :key="r.path"
                >
                  <th scope="row">
                    {{ r.path }}
                  </th>
                  <td>{{ r.value }}</td>
                </tr>
              </tbody>
            </table>
          </details>
          <details
            v-if="e.table"
            class="small"
            open
          >
            <summary>Measured values ({{ e.table.rows.length }}{{ e.table.truncated ? '+' : '' }})</summary>
            <div class="table-wrap values">
              <table class="data">
                <tbody>
                  <tr
                    v-for="r in e.table.rows"
                    :key="r.path"
                  >
                    <th
                      scope="row"
                      class="mono"
                    >
                      {{ r.path }}
                    </th>
                    <td class="num">
                      {{ r.value }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p
              v-if="e.table.truncated"
              class="hint"
            >
              Only the first {{ e.table.rows.length }} values are listed.
            </p>
          </details>
        </template>
      </div>

      <h4>Evidence reports mentioning {{ d.id }}</h4>
      <p
        v-if="!relatedReports.length"
        class="muted small"
      >
        None.
      </p>
      <ul
        v-else
        class="list-plain"
      >
        <li
          v-for="r in relatedReports"
          :key="r.id"
        >
          <EvidenceReportItem :info="r" />
        </li>
      </ul>
    </section>
  </article>
</template>

<style scoped>
.small { font-size: 11.5px; }
h2 { font-size: 16px; text-transform: none; letter-spacing: 0; color: var(--ink); }
h4 { font-size: 12px; margin: 12px 0 4px; color: var(--muted); }
.tags { margin: 8px 0 0; }
.claims { display: grid; gap: 8px; }
.claim { border-left: 2px solid var(--line-strong); padding-left: 8px; }
.claim p { margin: 0 0 2px; }
.statement { max-width: 90ch; }
.title { font-weight: 600; }
.evidence { border-top: 1px solid var(--line); padding-top: 6px; margin-top: 6px; }
.values { max-height: 360px; overflow: auto; }
tr:focus { outline: 2px solid var(--focus); outline-offset: -2px; }
.link { font-size: inherit; }
.nowrap { white-space: nowrap; }
</style>
