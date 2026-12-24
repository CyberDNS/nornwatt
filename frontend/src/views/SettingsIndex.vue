<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronRight, Search } from '@lucide/vue'
import { RouterLink } from 'vue-router'
import SetupChecklist from '../components/SetupChecklist.vue'
import { search, searchIndex } from '../config/settingsSearch'
import { useConfig } from '../config/useConfig'
import { settingsGroups } from '../settings'

// The settings list: the pages in groups, the everyday ones first.
const cfg = useConfig()
const groups = computed(() => settingsGroups())
const query = ref('')
const index = computed(() => (cfg.schema.value && cfg.file.value ? searchIndex(cfg.schema.value, cfg.file.value) : []))
const hits = computed(() => search(index.value, query.value))

function count(id: string): string | null {
  const file = cfg.file.value
  if (!file) return null
  const n = id === 'devices' ? file.devices.length + file.imported.length : id === 'tariffs' ? file.tariffs.length : null
  return n ? String(n) : null
}
</script>

<template>
  <div class="relative mb-4">
    <Search class="text-muted-foreground pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2" aria-hidden="true" />
    <input v-model="query" type="search" class="settings-search" :placeholder="$t('settings.search.placeholder')" :aria-label="$t('settings.search.placeholder')" data-testid="settings-search" />
  </div>
  <div v-if="query.trim()" class="bg-card divide-y overflow-hidden rounded-xl border" data-testid="search-results">
    <RouterLink v-for="(h, i) in hits" :key="i" :to="h.to" class="hover:bg-accent/60 focus-visible:bg-accent/60 flex items-center gap-4 px-4 py-2.5 outline-none sm:px-5">
      <span class="min-w-0 flex-1">
        <span class="block text-sm font-semibold">{{ h.title }}</span>
        <span v-if="h.where" class="text-muted-foreground block text-sm">{{ h.where }}</span>
      </span>
      <ChevronRight class="text-muted-foreground size-4.5 shrink-0" />
    </RouterLink>
    <p v-if="!hits.length" class="text-muted-foreground px-4 py-3 text-sm sm:px-5">{{ $t('settings.search.none') }}</p>
  </div>
  <SetupChecklist v-if="!query.trim()" class="mb-6" />
  <nav v-if="!query.trim()" class="flex flex-col gap-6" :aria-label="$t('settings.index.label')">
    <section v-for="group in groups" :key="group.id" :aria-labelledby="'settings-group-' + group.id" :data-testid="'settings-group-' + group.id">
      <h2 :id="'settings-group-' + group.id" class="text-muted-foreground mb-2 px-1 text-sm font-semibold">{{ group.title }}</h2>
      <div class="bg-card divide-y overflow-hidden rounded-xl border">
        <RouterLink
          v-for="page in group.pages" :key="page.id" :to="'/settings/' + page.id" :data-testid="'settings-' + page.id"
          class="hover:bg-accent/60 focus-visible:bg-accent/60 flex items-center gap-4 px-4 py-3 outline-none transition-colors sm:px-5"
        >
          <span class="flex size-10 shrink-0 items-center justify-center rounded-xl text-white shadow-xs" :class="page.tone">
            <component :is="page.icon" class="size-5" />
          </span>
          <span class="min-w-0 flex-1">
            <span class="block text-[0.95rem] font-semibold">{{ page.title }}</span>
            <span class="text-muted-foreground block text-sm">{{ page.description }}</span>
          </span>
          <span v-if="count(page.id)" class="bg-muted text-muted-foreground rounded-full px-2 py-0.5 text-xs font-medium tabular-nums">
            {{ count(page.id) }}
          </span>
          <ChevronRight class="text-muted-foreground size-4.5 shrink-0" />
        </RouterLink>
      </div>
    </section>
  </nav>
</template>
