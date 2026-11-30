<script setup lang="ts">
// Where the energy went, over a period of choice: the flows between the
// sources and what used the energy (/api/energy), as a diagram.
import type { Flow, FlowNode } from './EnergySankey.vue'
import { onMounted, onUnmounted, ref } from 'vue'
import { fetchEnergy } from '../api.js'
import { startOfToday } from '../lib/plotTime'
import EnergySankey from './EnergySankey.vue'
import RangeButtons from './RangeButtons.vue'

interface Range { label: string, days: number, untilNow: boolean }
// From the midnight `days` ago until now, or until the last midnight.
const RANGES: Range[] = [
  { label: 'Today', days: 0, untilNow: true },
  { label: 'Yesterday', days: 1, untilNow: false },
  { label: '7 days', days: 6, untilNow: true },
  { label: '30 days', days: 29, untilNow: true },
]
const range = ref<Range>(RANGES[0])
const pending = ref<Range | null>(null)
const nodes = ref<FlowNode[]>([])
const flows = ref<Flow[]>([])
const hourly = ref(false)
const loaded = ref(false)
let timer: ReturnType<typeof setInterval> | undefined

async function load(r: Range = range.value) {
  pending.value = r
  try {
    const midnight = startOfToday()
    const start = new Date(midnight.getTime() - r.days * 24 * 3600_000)
    const resp = await fetchEnergy(start, r.untilNow ? undefined : midnight)
    nodes.value = resp.nodes ?? []
    flows.value = resp.flows ?? []
    hourly.value = resp.resolution === '1h'
    range.value = r
  } finally {
    pending.value = null
    loaded.value = true
  }
}
onMounted(() => { load(); timer = setInterval(() => { if (range.value.untilNow) load() }, 5 * 60_000) })
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="panel full" aria-label="Where the energy went" data-testid="energy-flows">
    <div class="panel-head flows-head">
      <h2>Where the energy went</h2>
      <span class="link-row-sub" style="white-space:normal">from each source to what used it</span>
      <span class="ev-actions-spacer" />
      <RangeButtons :ranges="RANGES" :active="pending ?? range" @pick="load" />
    </div>
    <EnergySankey v-if="flows.length" :nodes="nodes" :flows="flows" />
    <p v-else class="text-muted-foreground py-8 text-center text-sm">{{ loaded ? 'No measurements in this period.' : 'Loading…' }}</p>
    <p v-if="hourly && flows.length" class="link-row-sub" style="white-space:normal">
      From hourly values: import and export within the same hour cancel out.
    </p>
  </section>
</template>

<style scoped>
.flows-head { flex-wrap: wrap; row-gap: 6px; }
.flows-head :deep(.range-btns) { margin-bottom: 0; }
</style>
