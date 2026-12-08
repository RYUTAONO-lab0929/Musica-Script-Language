<script setup lang="ts">
import { onBeforeUnmount, onMounted, provide } from 'vue'
import { createApi, defaultApiBase } from '~/lib/api'
import { createStudio } from '~/lib/studio'
import { STUDIO_KEY } from '~/composables/useStudio'

const config = useRuntimeConfig()
const base = (config.public.apiBase as string) || defaultApiBase(window.location.hostname)
const studio = createStudio(createApi(base))
provide(STUDIO_KEY, studio)

onMounted(() => void studio.init())
onBeforeUnmount(() => studio.dispose())
</script>

<template>
  <div class="studio">
    <a
      class="skip-link"
      href="#editor-heading"
    >Skip to editor</a>
    <StudioHeader />
    <main class="layout">
      <aside
        class="sidebar"
        aria-label="Composition"
      >
        <ComposePanel />
        <JobPanel />
        <HistoryPanel />
      </aside>
      <div class="workspace">
        <EditorPanel />
        <PreviewPanel />
        <TimelinePanel />
        <SpectrogramPanel />
      </div>
    </main>
  </div>
</template>
