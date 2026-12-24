<script setup lang="ts">
import type { SettingsPage } from '../settings'
import { RouterLink } from 'vue-router'

// The pages of one settings entry side by side (Planning | Control).  Each
// tab is a page with its own address, so links and the back button work.
defineProps<{ tabs: SettingsPage[], current: string, label: string }>()
</script>

<template>
  <nav class="cfg-tabs" :aria-label="label" data-testid="settings-tabs">
    <RouterLink v-for="tab in tabs" :key="tab.id" :to="'/settings/' + tab.id" replace
                :class="{ on: tab.id === current }" :aria-current="tab.id === current ? 'page' : undefined">{{ tab.tab }}</RouterLink>
  </nav>
</template>
