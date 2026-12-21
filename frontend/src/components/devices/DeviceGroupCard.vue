<script setup lang="ts">
// A card of devices of one kind (Batteries, Cars, Heating and cooling,
// Appliances, and on All devices also Solar and Meters): the same head on
// every card (icon, title, link to the group's page where it has one) and
// one DeviceNow row per device.
import type { Component } from 'vue'
import { RouterLink } from 'vue-router'

defineProps<{ title: string, icon: Component, to?: string | null, linkText?: string | null }>()
</script>

<template>
  <section class="panel group-card" :aria-label="title">
    <div class="panel-head">
      <component :is="icon" class="text-muted-foreground size-4" aria-hidden="true" />
      <h2>{{ title }}</h2>
      <RouterLink v-if="to" :to="to" class="section-link">{{ linkText ?? title }} ›</RouterLink>
    </div>
    <div class="group-card-rows">
      <slot />
    </div>
    <slot name="foot" />
  </section>
</template>

<style scoped>
.group-card-rows { display: flex; flex-direction: column; }
</style>
