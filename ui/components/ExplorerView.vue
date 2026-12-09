<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useApi } from '~/composables/useApi'
import { axisTicks, buildTimeline, profileMatches, profileTags, yearToX } from '~/lib/library'
import { createLoader } from '~/lib/loader'
import { toHash } from '~/lib/navigation'

const api = useApi()
const list = createLoader(() => api.profiles())
const kind = ref('')
const tag = ref('')

const W = 1000
const all = computed(() => list.state.data?.profiles ?? [])
const tags = computed(() => profileTags(all.value))
const kinds = computed(() => [...new Set(all.value.map(p => p.kind))].sort())
const timeline = computed(() => buildTimeline(all.value.filter(p => profileMatches(p, kind.value, tag.value))))
const ticks = computed(() => axisTicks(timeline.value.domain))

function bar(start: number, end: number) {
  const x0 = yearToX(start, timeline.value.domain, W)
  const x1 = yearToX(end + 1, timeline.value.domain, W)
  return { x: x0, width: Math.max(4, x1 - x0) }
}

onMounted(() => void list.load())
</script>

<template>
  <div class="view">
    <section
      class="panel"
      aria-labelledby="explorer-heading"
    >
      <div class="panel-head">
        <h2 id="explorer-heading">
          Music history explorer
        </h2>
      </div>
      <p class="hint prose">
        Knowledge profiles placed by the period their own scope states. Nothing is inferred: a work group
        without a period of its own is listed under “No stated period”. Open a profile for its claims,
        sources and analysis evidence.
      </p>
      <div class="toolbar">
        <div>
          <label for="explorer-kind">Kind</label>
          <select
            id="explorer-kind"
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
        <div>
          <label for="explorer-tag">Style or culture</label>
          <select
            id="explorer-tag"
            v-model="tag"
          >
            <option value="">
              all
            </option>
            <option
              v-for="t in tags"
              :key="t"
              :value="t"
            >
              {{ t }}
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
        v-else-if="!list.state.data"
        class="muted"
      >
        Loading…
      </p>
      <template v-else>
        <p
          v-if="!timeline.rows.length"
          class="empty"
        >
          No dated profile matches.
        </p>
        <div
          v-else
          class="timeline"
        >
          <div
            class="axis"
            aria-hidden="true"
          >
            <span />
            <svg
              :viewBox="`0 0 ${W} 18`"
              preserveAspectRatio="none"
              class="axis-svg"
            >
              <g
                v-for="t in ticks"
                :key="t"
              >
                <line
                  :x1="yearToX(t, timeline.domain, W)"
                  :x2="yearToX(t, timeline.domain, W)"
                  y1="12"
                  y2="18"
                  class="tick"
                />
              </g>
            </svg>
            <div class="tick-labels">
              <span
                v-for="t in ticks"
                :key="t"
                class="num"
              >{{ t }}</span>
            </div>
          </div>
          <ol
            class="list-plain rows"
            aria-label="Profiles by period"
            data-testid="explorer-rows"
          >
            <li
              v-for="r in timeline.rows"
              :key="r.id"
              :class="{ child: r.depth > 0 }"
            >
              <a
                class="pick row"
                :href="toHash({ view: 'library', param: r.id })"
                :aria-label="`${r.name}, ${r.kind}, ${r.start} to ${r.end}${r.label ? `, ${r.label}` : ''}`"
              >
                <span class="label">
                  <span class="name">{{ r.name }}</span>
                  <span class="muted small num">{{ r.start }}–{{ r.end }}</span>
                </span>
                <svg
                  :viewBox="`0 0 ${W} 12`"
                  preserveAspectRatio="none"
                  class="bar-svg"
                  aria-hidden="true"
                >
                  <line
                    v-for="t in ticks"
                    :key="t"
                    :x1="yearToX(t, timeline.domain, W)"
                    :x2="yearToX(t, timeline.domain, W)"
                    y1="0"
                    y2="12"
                    class="grid"
                  />
                  <rect
                    :x="bar(r.start, r.end).x"
                    :width="bar(r.start, r.end).width"
                    y="2"
                    height="8"
                    rx="2"
                    :class="['bar', r.kind]"
                  />
                </svg>
              </a>
            </li>
          </ol>
        </div>
        <template v-if="timeline.undated.length">
          <h3>No stated period</h3>
          <ul
            class="list-plain"
            data-testid="explorer-undated"
          >
            <li
              v-for="p in timeline.undated"
              :key="p.id"
            >
              <a
                class="pick"
                :href="toHash({ view: 'library', param: p.id })"
              >{{ p.name }} <span class="muted small mono">{{ p.id }}</span></a>
            </li>
          </ul>
        </template>
      </template>
    </section>
  </div>
</template>

<style scoped>
.small { font-size: 11px; }
.timeline { margin-top: 12px; }
.axis, .row { display: grid; grid-template-columns: minmax(200px, 30%) 1fr; gap: 8px; align-items: center; }
.axis { position: relative; }
.axis-svg { width: 100%; height: 18px; grid-column: 2; grid-row: 1; }
.tick-labels { grid-column: 2; grid-row: 1; display: flex; justify-content: space-between; font-size: 10.5px; color: var(--muted); align-self: start; }
.tick { stroke: var(--line-strong); }
.rows { display: grid; gap: 1px; }
.child .label { padding-left: 14px; }
.label { display: grid; min-width: 0; }
.name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bar-svg { width: 100%; height: 12px; }
.grid { stroke: var(--line); }
.bar { fill: var(--note); }
.bar.work-group { fill: var(--synth); }
.bar.culture { fill: var(--audio); }
.bar.period { fill: var(--curve); }
</style>
