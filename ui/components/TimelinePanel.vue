<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useStudio } from '~/composables/useStudio'
import { buildTimeline, timeTicks, type CurveLane, type EventBox, type Lane } from '~/lib/timeline'

const { state, revealLine } = useStudio()

const LABEL_W = 150
const EVENT_H = 56
const CURVE_H = 34
const AXIS_H = 20
const MAX_LIST = 300

const host = ref<HTMLElement | null>(null)
const width = ref(800)
let ro: ResizeObserver | null = null
onMounted(() => {
  ro = new ResizeObserver(([entry]) => {
    if (entry) width.value = Math.max(320, entry.contentRect.width)
  })
  if (host.value) ro.observe(host.value)
})
onBeforeUnmount(() => ro?.disconnect())

const model = computed(() => (state.output?.ir ? buildTimeline(state.output.ir) : null))
const plotW = computed(() => width.value - LABEL_W - 8)
const x = (t: number) => LABEL_W + (model.value && model.value.duration > 0 ? (t / model.value.duration) * plotW.value : 0)

const rows = computed(() => {
  let y = AXIS_H
  return (model.value?.lanes ?? []).map((lane) => {
    const h = lane.kind === 'events' ? EVENT_H : CURVE_H
    const row = { lane, y, h }
    y += h
    return row
  })
})
const height = computed(() => {
  const last = rows.value[rows.value.length - 1]
  return last ? last.y + last.h + 4 : AXIS_H + 40
})
const ticks = computed(() => (model.value ? timeTicks(model.value.duration, Math.max(4, Math.floor(plotW.value / 90))) : []))

function eventRect(e: EventBox, y: number, h: number) {
  const pad = 6
  const w = Math.max(2, x(e.start + e.dur) - x(e.start))
  if (e.y === null) return { x: x(e.start), y: y + pad, width: w, height: h - 2 * pad }
  const bar = 6
  return { x: x(e.start), y: y + pad + (1 - e.y) * (h - 2 * pad - bar), width: w, height: bar }
}

function curvePath(lane: CurveLane, y: number, h: number) {
  const pad = 5
  return lane.points
    .map(([t, v], i) => `${i ? 'L' : 'M'}${x(t).toFixed(1)},${(y + pad + (1 - v) * (h - 2 * pad)).toFixed(1)}`)
    .join(' ')
}

function fmt(v: number) {
  const a = Math.abs(v)
  if (a >= 1000) return `${(v / 1000).toFixed(a >= 10000 ? 0 : 1)}k`
  if (a >= 10 || a === 0) return v.toFixed(0)
  return v.toFixed(2)
}

function laneLabel(lane: Lane) {
  if (lane.kind === 'events') return { title: lane.id, sub: `${lane.instrument}${lane.bus ? ` → ${lane.bus}` : ''}` }
  return {
    title: `${lane.owner} · ${lane.target}`,
    sub: `${fmt(lane.min)}–${fmt(lane.max)}${lane.unit ? ` ${lane.unit}` : ''} · ${lane.interp}${lane.logScale ? ' · log' : ''}`,
  }
}

function eventTitle(lane: string, e: EventBox) {
  return `${lane}: ${e.kind} ${e.label} @ ${e.start.toFixed(3)} s for ${e.dur.toFixed(3)} s${e.line ? ` (line ${e.line})` : ''}`
}

const listed = computed(() => {
  const out: { lane: string, e: EventBox }[] = []
  for (const l of model.value?.lanes ?? []) {
    if (l.kind !== 'events') continue
    for (const e of l.events) {
      if (out.length >= MAX_LIST) return out
      out.push({ lane: l.id, e })
    }
  }
  return out
})

function open(e: EventBox) {
  if (e.line) revealLine(e.line)
}
</script>

<template>
  <section
    class="panel"
    aria-labelledby="timeline-heading"
  >
    <div class="panel-head">
      <h2 id="timeline-heading">
        Timeline
      </h2>
      <span
        v-if="model"
        class="muted small"
        data-testid="timeline-counts"
      >
        {{ model.counts.note }} notes · {{ model.counts.synth }} synth · {{ model.counts.audio }} audio ·
        {{ model.counts.curves }} control curves · {{ model.duration.toFixed(2) }} s
      </span>
    </div>
    <div
      ref="host"
      class="host"
    >
      <p
        v-if="state.output?.irError"
        class="error-text"
      >
        {{ state.output.irError }}
      </p>
      <p
        v-else-if="!model"
        class="empty"
      >
        The Music IR of the rendered piece appears here.
      </p>
      <svg
        v-else
        :width="width"
        :height="height"
        role="img"
        :aria-label="`Timeline of ${model.title}: ${model.lanes.length} lanes over ${model.duration.toFixed(1)} seconds`"
        data-testid="timeline"
      >
        <g class="axis">
          <g
            v-for="t in ticks"
            :key="t"
          >
            <line
              :x1="x(t)"
              :x2="x(t)"
              :y1="AXIS_H - 4"
              :y2="height"
              class="grid"
            />
            <text
              v-if="x(t) < width - 28"
              :x="x(t) + 3"
              :y="AXIS_H - 7"
            >{{ t }}s</text>
          </g>
        </g>
        <g
          v-for="(r, i) in rows"
          :key="r.lane.id"
        >
          <rect
            :x="0"
            :y="r.y"
            :width="width"
            :height="r.h"
            :class="i % 2 ? 'band odd' : 'band'"
          />
          <text
            :x="6"
            :y="r.y + 15"
            class="lane-title"
          >{{ laneLabel(r.lane).title }}</text>
          <text
            :x="6"
            :y="r.y + 28"
            class="lane-sub"
          >{{ laneLabel(r.lane).sub }}</text>
          <template v-if="r.lane.kind === 'events'">
            <rect
              v-for="(e, j) in r.lane.events"
              :key="j"
              v-bind="eventRect(e, r.y, r.h)"
              :class="['ev', e.kind]"
              rx="1.5"
              @click="open(e)"
            >
              <title>{{ eventTitle(r.lane.id, e) }}</title>
            </rect>
          </template>
          <path
            v-else
            :d="curvePath(r.lane, r.y, r.h)"
            class="curve"
          />
        </g>
        <line
          :x1="x(state.playhead)"
          :x2="x(state.playhead)"
          :y1="0"
          :y2="height"
          class="playhead"
        />
      </svg>
    </div>
    <details
      v-if="model && listed.length"
      class="list"
    >
      <summary>Event list ({{ listed.length }}{{ listed.length >= MAX_LIST ? '+' : '' }})</summary>
      <ul>
        <li
          v-for="(item, k) in listed"
          :key="k"
        >
          <button
            type="button"
            class="link"
            :disabled="!item.e.line"
            @click="open(item.e)"
          >
            {{ eventTitle(item.lane, item.e) }}
          </button>
        </li>
      </ul>
    </details>
  </section>
</template>

<style scoped>
.host { width: 100%; overflow-x: auto; }
svg { display: block; font: 11px var(--sans); }
.small { font-size: 11px; }
.band { fill: transparent; }
.band.odd { fill: var(--gutter); }
.grid { stroke: var(--line); stroke-width: 1; }
.axis text { fill: var(--muted); font-family: var(--mono); font-size: 10px; }
.lane-title { fill: var(--ink); font-weight: 600; }
.lane-sub { fill: var(--muted); font-size: 10px; }
.ev { cursor: pointer; opacity: 0.85; }
.ev:hover { opacity: 1; }
.ev.note { fill: var(--note); }
.ev.synth { fill: var(--synth); opacity: 0.5; }
.ev.audio { fill: var(--audio); opacity: 0.6; }
.curve { fill: none; stroke: var(--curve); stroke-width: 1.5; }
.playhead { stroke: var(--error); stroke-width: 1; pointer-events: none; }
.list { margin-top: 8px; font-size: 12px; }
.list ul { max-height: 200px; overflow: auto; margin: 6px 0 0; padding-left: 18px; }
</style>
