<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { createApi, defaultApiBase } from '~/lib/api'
import { parseHash, toHash, type Route, type ViewId } from '~/lib/navigation'
import { createStudio } from '~/lib/studio'
import { STUDIO_KEY } from '~/composables/useStudio'
import { API_KEY, NAV_KEY } from '~/composables/useApi'

const config = useRuntimeConfig()
const base = (config.public.apiBase as string) || defaultApiBase(window.location.hostname)
const api = createApi(base)
const studio = createStudio(api)
provide(STUDIO_KEY, studio)
provide(API_KEY, api)

// Screens are client-side views selected by the URL hash (#/library/composer.bach). The
// Studio stays mounted (v-show) so its editor, audio and running job survive navigation.
const route = ref<Route>(parseHash(window.location.hash))
const content = ref<HTMLElement | null>(null)

function go(view: ViewId, param: string | null = null) {
  const hash = toHash({ view, param })
  if (window.location.hash === hash) route.value = parseHash(hash)
  else window.location.hash = hash
}
provide(NAV_KEY, { route, go })

function onHash() {
  route.value = parseHash(window.location.hash)
}

// move keyboard focus to the new screen (not on first load)
watch(() => route.value.view, () => {
  void nextTick(() => content.value?.focus({ preventScroll: false }))
})

function skipToContent() {
  content.value?.focus()
}

onMounted(() => {
  window.addEventListener('hashchange', onHash)
  void studio.init()
})
onBeforeUnmount(() => {
  window.removeEventListener('hashchange', onHash)
  studio.dispose()
})
</script>

<template>
  <div class="studio">
    <a
      class="skip-link"
      href="#content"
      @click.prevent="skipToContent"
    >Skip to content</a>
    <StudioHeader />
    <AppNav />
    <main
      id="content"
      ref="content"
      tabindex="-1"
      class="content"
    >
      <div
        v-show="route.view === 'studio'"
        class="layout"
      >
        <aside
          class="sidebar"
          aria-label="Composition"
        >
          <ComposePanel />
          <JobPanel />
          <DossierResultPanel />
          <HistoryPanel />
        </aside>
        <div class="workspace">
          <EditorPanel />
          <PreviewPanel />
          <TimelinePanel />
          <SpectrogramPanel />
        </div>
      </div>
      <LibraryView
        v-if="route.view === 'library'"
        :profile-id="route.param"
      />
      <ExplorerView v-else-if="route.view === 'explorer'" />
      <AssetsView
        v-else-if="route.view === 'assets'"
        :asset-id="route.param"
      />
      <AnalysisView
        v-else-if="route.view === 'analysis'"
        :job-id="route.param"
      />
      <RenderSettingsView v-else-if="route.view === 'settings'" />
      <ProjectHistoryView v-else-if="route.view === 'history'" />
      <DiagnosticsView v-else-if="route.view === 'diagnostics'" />
    </main>
  </div>
</template>
