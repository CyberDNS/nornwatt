<script setup lang="ts">
import type { Component } from 'vue'
import type { FlowTile } from '../../composables/usePowerFlow'
import type { GroupKey } from '../../lib/colors'
import { BatteryMedium, Car, Heater, House, Sun, UtilityPole } from '@lucide/vue'
import { computed } from 'vue'
import { t } from '../../i18n'
import { IDLE_W } from '../../composables/usePowerFlow'
import { fmtPower } from '../../lib/format'
import { colours } from '../../stores/appearance'

// Right now: where the power comes from and where it goes, as two bars of
// the same length.  Each part has its symbol, power and name; a part that
// carries nothing is left out.
const props = defineProps<{ tiles: FlowTile[] }>()

const LOOK: Record<FlowTile['id'], [Component, GroupKey]> = {
  solar: [Sun, 'solar'], grid: [UtilityPole, 'grid_import'], battery: [BatteryMedium, 'battery'],
  ev: [Car, 'car'], heating: [Heater, 'heating'], home: [House, 'home'],
}
const FROM = ['producing', 'importing', 'discharging']

const sides = computed(() => {
  const c = colours()
  const parts = props.tiles.filter(p => p.dir !== 'idle' && p.w > IDLE_W).map(p => ({
    ...p, icon: LOOK[p.id][0], color: c.group(p.dir === 'exporting' ? 'grid_export' : LOOK[p.id][1]), from: FROM.includes(p.dir),
  }))
  return [
    { key: 'from', word: t('home.now.from'), parts: parts.filter(p => p.from).sort((a, b) => b.w - a.w) },
    { key: 'to', word: t('home.now.to'), parts: parts.filter(p => !p.from).sort((a, b) => b.w - a.w) },
  ].filter(s => s.parts.length)
})
const aria = (s: { word: string, parts: { w: number, label: string }[] }) =>
  `${s.word}: ${s.parts.map(p => `${fmtPower(p.w)} ${p.label}`).join(', ')}`
</script>

<template>
  <div class="balance" data-testid="now-balance">
    <div v-for="s in sides" :key="s.key" class="side" :data-testid="`now-${s.key}`" role="group" :aria-label="aria(s)">
      <span class="word" aria-hidden="true">{{ s.word }}</span>
      <div class="bar" aria-hidden="true">
        <span v-for="p in s.parts" :key="p.id" :style="{ flexGrow: p.w, background: p.color }" />
      </div>
      <ul aria-hidden="true">
        <li v-for="p in s.parts" :key="p.id" :data-testid="`now-part-${p.id}`">
          <component :is="p.icon" :size="17" :style="{ color: p.color }" />
          <strong>{{ fmtPower(p.w) }}</strong><span>{{ p.label }}</span>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.balance { display: grid; gap: 14px; }
.side { display: grid; grid-template-columns: 44px minmax(0, 1fr); align-items: center; row-gap: 6px; }
.word { color: var(--muted-foreground); font-size: .9rem; }
.bar { display: flex; gap: 2px; height: 14px; }
.bar span { min-width: 4px; flex-basis: 0; }
.bar span:first-child { border-radius: 7px 0 0 7px; }
.bar span:last-child { border-radius: 0 7px 7px 0; }
.bar span:only-child { border-radius: 7px; }
ul { grid-column: 2; display: flex; flex-wrap: wrap; gap: 4px 16px; list-style: none; margin: 0; padding: 0; }
li { display: inline-flex; align-items: center; gap: 5px; font-variant-numeric: tabular-nums; }
li strong { font-weight: 650; white-space: nowrap; }
li span { color: var(--muted-foreground); font-size: .84rem; }
</style>
