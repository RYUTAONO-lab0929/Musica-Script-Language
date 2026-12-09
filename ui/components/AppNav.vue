<script setup lang="ts">
import { useNav } from '~/composables/useApi'
import { toHash, VIEWS } from '~/lib/navigation'

const { route } = useNav()
</script>

<template>
  <nav
    class="app-nav"
    aria-label="Screens"
  >
    <ul>
      <li
        v-for="v in VIEWS"
        :key="v.id"
      >
        <a
          :href="toHash({ view: v.id, param: null })"
          :aria-current="route.view === v.id ? 'page' : undefined"
          :data-testid="`nav-${v.id}`"
        >{{ v.label }}</a>
      </li>
    </ul>
  </nav>
</template>

<style scoped>
.app-nav { border-bottom: 1px solid var(--line); background: var(--panel); padding: 0 12px; overflow-x: auto; }
ul { list-style: none; margin: 0; padding: 0; display: flex; gap: 2px; }
a {
  display: block; padding: 8px 10px; font-size: 13px; color: var(--muted); text-decoration: none;
  border-bottom: 2px solid transparent; white-space: nowrap;
}
a:hover { color: var(--ink); }
a[aria-current='page'] { color: var(--ink); border-bottom-color: var(--accent); font-weight: 600; }
</style>
