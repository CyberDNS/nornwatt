<script setup lang="ts">
import { ListChecks, X } from '@lucide/vue'
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { injectStatus } from '../composables/useStatus'
import { te } from '../i18n'

// What the installation still lacks for a good plan (core/setup_checklist),
// each with what it is good for and a link to where it is done.  An item can
// be put aside: "I don't have that" is remembered in this browser.
const LINKS: Record<string, string> = {
  grid_meter: '/settings/devices?add=meter', purchase_price: '/settings/tariffs', solar_forecast: '/settings/forecasts',
  feed_in_price: '/settings/tariffs', car: '/settings/devices?add=vehicle', charger: '/settings/devices?add=charger',
}
const KEY = 'nornwatt.setup.skipped'
function stored(): string[] {
  try { return JSON.parse(localStorage.getItem(KEY) ?? '[]') as string[] } catch { return [] }
}
const skipped = ref<string[]>(stored())
const status = injectStatus()
const items = computed(() => (status.value?.configuration?.missing ?? [])
  .filter(i => !skipped.value.includes(i) && te(`shell.checklist.item.${i}.title`)))
function skip(id: string) {
  skipped.value = [...skipped.value, id]
  try { localStorage.setItem(KEY, JSON.stringify(skipped.value)) } catch { /* comes back next time */ }
}
</script>

<template>
  <section v-if="items.length" class="panel full checklist" data-testid="setup-checklist" :aria-label="$t('shell.checklist.title')">
    <h2><ListChecks class="size-4" aria-hidden="true" /> {{ $t('shell.checklist.title') }}</h2>
    <ul>
      <li v-for="id in items" :key="id" :data-item="id">
        <span class="min-w-0 flex-1">
          <span class="block font-medium">{{ $t(`shell.checklist.item.${id}.title`) }}</span>
          <span class="text-muted-foreground block text-sm">{{ $t(`shell.checklist.item.${id}.why`) }}</span>
        </span>
        <RouterLink class="btn btn-neutral" :to="LINKS[id]">{{ $t(`shell.checklist.item.${id}.action`) }}</RouterLink>
        <button type="button" class="checklist-skip" :aria-label="$t('shell.checklist.skip', { item: $t(`shell.checklist.item.${id}.title`) })"
                :title="$t('shell.checklist.skipShort')" @click="skip(id)"><X class="size-4" /></button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.checklist h2 { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.checklist li { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; padding: 10px 0; border-top: 1px solid var(--border); }
.checklist li:first-child { border-top: 0; }
.checklist-skip { color: var(--muted-foreground); padding: 6px; border-radius: 6px; cursor: pointer; }
.checklist-skip:hover, .checklist-skip:focus-visible { background: var(--accent); color: var(--foreground); }
@media (max-width: 640px) { .checklist li > .min-w-0 { flex-basis: 100%; } }
</style>
