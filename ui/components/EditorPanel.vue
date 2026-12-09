<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useStudio } from '~/composables/useStudio'
import { hasErrors, markersByLine, offsetOf, positionOf, sortDiagnostics } from '~/lib/editor'
import type { Diagnostic } from '~/lib/types'

const { state, setSource, format, render, revealLine } = useStudio()

const textarea = ref<HTMLTextAreaElement | null>(null)
const gutter = ref<HTMLElement | null>(null)
const cursor = ref({ line: 1, column: 1 })

const lineCount = computed(() => state.source.split('\n').length)
const markers = computed(() => markersByLine(state.diagnostics))
const diags = computed(() => sortDiagnostics(state.diagnostics))
const errorCount = computed(() => state.diagnostics.filter(d => d.severity === 'error').length)
const warnCount = computed(() => state.diagnostics.filter(d => d.severity === 'warning').length)
// The button reflects the last known diagnostics; render() itself re-checks the exact text
// first, so a keystroke inside the /check debounce cannot submit unchecked source.
const canRender = computed(() => !!state.backend && !state.busy && !state.opening && !hasErrors(state.diagnostics))
// Screen-reader summary: changes (and is announced) only when the outcome changes,
// not on every debounced "checking…" while typing.
const announcement = computed(() => {
  if (state.checkError) return `Check failed: ${state.checkError}`
  if (errorCount.value) return `${errorCount.value} error${errorCount.value > 1 ? 's' : ''}`
  return warnCount.value ? `No errors, ${warnCount.value} warning${warnCount.value > 1 ? 's' : ''}` : 'No errors'
})

function onInput(e: Event) {
  setSource((e.target as HTMLTextAreaElement).value)
  updateCursor()
}

function updateCursor() {
  const el = textarea.value
  if (el) cursor.value = positionOf(el.value, el.selectionStart)
}

function syncScroll() {
  if (gutter.value && textarea.value) gutter.value.scrollTop = textarea.value.scrollTop
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
    e.preventDefault()
    // not canRender: the diagnostics shown may be for older text; render() checks this text
    if (state.backend && !state.busy) void render()
  }
}

function jump(d: Diagnostic) {
  revealLine(d.line || 1, d.column || 1)
}

// focus and select a location requested elsewhere (diagnostics list, timeline events)
watch(
  () => state.reveal,
  async (r) => {
    const el = textarea.value
    if (!r || !el) return
    await nextTick()
    const start = offsetOf(el.value, r.line, r.column)
    const lineEnd = el.value.indexOf('\n', start)
    el.focus()
    el.setSelectionRange(start, lineEnd < 0 ? el.value.length : lineEnd)
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 18
    el.scrollTop = Math.max(0, (r.line - 3) * lineHeight)
    syncScroll()
    updateCursor()
  },
)
</script>

<template>
  <section
    class="panel"
    aria-labelledby="editor-heading"
  >
    <div class="panel-head">
      <h2
        id="editor-heading"
        tabindex="-1"
      >
        MusicaScript editor
      </h2>
      <div class="actions">
        <span
          class="visually-hidden"
          role="status"
          aria-live="polite"
          aria-atomic="true"
          data-testid="check-announcement"
        >{{ announcement }}</span>
        <span
          class="status"
          aria-hidden="true"
          data-testid="check-status"
        >
          <template v-if="state.checking">checking…</template>
          <template v-else-if="state.checkError"><span class="error-text">{{ state.checkError }}</span></template>
          <template v-else-if="errorCount">
            <span
              class="dot err"
              aria-hidden="true"
            />
            <span class="error-text">{{ errorCount }} error{{ errorCount > 1 ? 's' : '' }}</span>
          </template>
          <template v-else>
            <span
              class="dot ok"
              aria-hidden="true"
            />
            <span>no errors</span>
            <span
              v-if="warnCount"
              class="warning-text"
            >, {{ warnCount }} warning{{ warnCount > 1 ? 's' : '' }}</span>
          </template>
        </span>
        <button
          type="button"
          :disabled="!state.backend"
          @click="format()"
        >
          Format
        </button>
        <label
          class="inline"
          for="render-sr"
        >Render rate (Hz)</label>
        <select
          id="render-sr"
          v-model.number="state.renderSampleRate"
          class="rate"
        >
          <option
            v-for="sr in state.backend?.limits.sample_rates ?? [48000]"
            :key="sr"
            :value="sr"
          >
            {{ sr }}
          </option>
        </select>
        <button
          class="primary"
          type="button"
          :disabled="!canRender"
          aria-keyshortcuts="Control+Enter Meta+Enter"
          data-testid="render-button"
          @click="render()"
        >
          Render
        </button>
      </div>
    </div>

    <div
      class="editor"
      :class="{ invalid: errorCount > 0 }"
    >
      <div
        ref="gutter"
        class="gutter"
        aria-hidden="true"
      >
        <div
          v-for="n in lineCount"
          :key="n"
          class="ln"
          :class="markers.get(n)"
        >
          <span class="mark" />{{ n }}
        </div>
      </div>
      <textarea
        ref="textarea"
        :value="state.source"
        class="code"
        spellcheck="false"
        autocapitalize="off"
        autocomplete="off"
        wrap="off"
        aria-label="MusicaScript source"
        aria-describedby="editor-help editor-diagnostics"
        :aria-invalid="errorCount > 0"
        data-testid="editor"
        @input="onInput"
        @scroll="syncScroll"
        @keyup="updateCursor"
        @click="updateCursor"
        @keydown="onKeydown"
      />
    </div>
    <p
      id="editor-help"
      class="hint"
    >
      <span class="num">Ln {{ cursor.line }}, Col {{ cursor.column }}</span> ·
      Diagnostics come from the backend <code>/check</code> as you type. Ctrl/⌘+Enter renders.
    </p>

    <div id="editor-diagnostics">
      <h3 class="visually-hidden">
        Diagnostics
      </h3>
      <ul
        v-if="diags.length"
        class="diags"
        data-testid="diagnostics"
      >
        <li
          v-for="(d, i) in diags"
          :key="i"
          :class="d.severity"
        >
          <button
            type="button"
            class="link loc num"
            @click="jump(d)"
          >
            {{ d.line ? `${d.line}:${d.column}` : '—' }}
          </button>
          <span class="sev">{{ d.severity }}</span>
          <code>{{ d.code }}</code>
          <span>{{ d.message }}</span>
          <span
            v-if="d.hint"
            class="muted"
          > — {{ d.hint }}</span>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.editor {
  display: grid; grid-template-columns: auto 1fr; border: 1px solid var(--line-strong);
  border-radius: var(--radius); overflow: hidden; height: 360px; background: var(--code-bg);
}
.editor.invalid { border-color: var(--error); }
.gutter {
  overflow: hidden; background: var(--gutter); color: var(--muted); text-align: right;
  padding: 8px 6px 8px 4px; font: 12.5px/18px var(--mono); user-select: none; min-width: 46px;
}
.ln { display: flex; align-items: center; justify-content: flex-end; gap: 4px; height: 18px; }
.mark { width: 6px; height: 6px; border-radius: 50%; }
.ln.error .mark { background: var(--error); }
.ln.warning .mark { background: var(--warning); }
.ln.info .mark { background: var(--muted); }
.ln.error { color: var(--error); font-weight: 600; }
.code {
  border: 0; border-radius: 0; resize: none; height: 100%; padding: 8px 10px; white-space: pre;
  overflow: auto; font: 12.5px/18px var(--mono); tab-size: 2; background: transparent;
}
.code:focus-visible { outline: none; box-shadow: inset 0 0 0 2px var(--focus); }
.diags { list-style: none; padding: 0; margin: 8px 0 0; display: grid; gap: 4px; font-size: 12.5px; }
.diags li { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; }
.diags .sev { font-weight: 600; text-transform: uppercase; font-size: 11px; }
.diags .error .sev { color: var(--error); }
.diags .warning .sev { color: var(--warning); }
.loc { min-width: 48px; text-align: left; }
.inline { display: inline; margin: 0; }
.rate { width: auto; padding: 5px 6px; }
</style>
