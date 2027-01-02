<script setup lang="ts">
// Where the energy of a period came from and where it went, as two bars of
// 100 %: "Came from" (solar, the batteries, the grid per tariff) over "Went
// to" (household, heating and cooling, cars, the batteries, the grid), each
// part labelled in kWh.
import type { Flow, FlowNode } from '../../lib/energyFlows'
import { computed } from 'vue'
import { chartColors } from '../../stores/appearance'
import { flowBars, nodeColor } from '../../lib/energyFlows'
import { fmt, fmtKwh } from '../../lib/format'
import { t } from '../../i18n'

const props = defineProps<{ nodes: FlowNode[], flows: Flow[] }>()
const bars = computed(() => {
  const c = chartColors()
  const b = flowBars(props.nodes, props.flows)
  const grids = b.from.filter(p => p.id.startsWith('grid:')).map(p => p.id)
  const colored = (list: typeof b.from) => list.map(p => ({ ...p, color: nodeColor(p.id, c, grids.indexOf(p.id)) }))
  return [
    { key: 'from', title: t('savings.flows.cameFrom'), parts: colored(b.from) },
    { key: 'to', title: t('savings.flows.wentTo'), parts: colored(b.to) },
  ]
})
</script>

<template>
  <div class="energy-bars" data-testid="energy-bars">
    <div v-for="bar in bars" :key="bar.key" class="bar-block">
      <div class="bar-title">{{ bar.title }}</div>
      <div class="bar" role="img" :aria-label="$t('savings.flows.barAria', { title: bar.title, parts: bar.parts.map(p => $t('savings.flows.barPart', { label: p.label, kwh: fmtKwh(p.kwh) })).join(', ') })">
        <span
          v-for="p in bar.parts" :key="p.id" class="bar-part" :style="{ flexGrow: p.share, background: p.color }"
          :title="$t('savings.flows.partTitle', { label: p.label, kwh: fmtKwh(p.kwh), share: `${fmt(p.share * 100, 0)} %` })"
        />
      </div>
      <ul class="bar-legend">
        <li v-for="p in bar.parts" :key="p.id">
          <span class="dot" :style="{ background: p.color }" />
          <span class="name">{{ p.label }}</span>
          <span class="kwh">{{ fmtKwh(p.kwh) }}</span>
          <span class="share">{{ fmt(p.share * 100, 0) }} %</span>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.energy-bars { display: flex; flex-direction: column; gap: 16px; }
.bar-title { font-size: .8rem; color: var(--muted-foreground); margin-bottom: 4px; }
.bar { display: flex; height: 22px; border-radius: 5px; overflow: hidden; gap: 2px; background: var(--muted); }
.bar-part { flex-basis: 0; min-width: 3px; }
.bar-legend { display: flex; flex-wrap: wrap; gap: 4px 16px; margin-top: 6px; font-size: .8rem; }
.bar-legend li { display: flex; align-items: center; gap: 6px; }
.dot { width: 9px; height: 9px; border-radius: 2px; flex: none; }
.name { font-weight: 550; }
.kwh { font-variant-numeric: tabular-nums; }
.share { color: var(--muted-foreground); font-variant-numeric: tabular-nums; }
</style>
