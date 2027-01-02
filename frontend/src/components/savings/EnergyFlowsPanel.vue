<script setup lang="ts">
// Where the energy went, over a period of choice (/api/energy): what it
// came from and what it went to, as two bars of 100 %.
import type { Flow, FlowNode } from '../../lib/energyFlows'
import { computed, onMounted, ref } from 'vue'
import { fetchEnergy } from '../../api'
import { fmt } from '../../lib/format'
import { startOfToday } from '../../lib/plotTime'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import EnergyBars from './EnergyBars.vue'
import InfoHint from '../InfoHint.vue'
import RangeButtons from '../RangeButtons.vue'
import { usePolling } from '../../composables/usePolling'

interface Range { days: number, untilNow: boolean }
// From the midnight `days` ago until now, or until the last midnight.
const RANGES: Range[] = [
  { days: 0, untilNow: true },
  { days: 1, untilNow: false },
  { days: 6, untilNow: true },
  { days: 29, untilNow: true },
]
const rangeLabel = (r: Range) => r.days === 0 ? t('savings.flows.today')
  : !r.untilNow ? t('savings.flows.yesterday')
    : t('savings.flows.days', { n: fmt(r.days + 1) }, r.days + 1)
const ranges = computed(() => RANGES.map(r => ({ ...r, label: rangeLabel(r) })))
const shown = (r: Range) => ranges.value.find(x => x.days === r.days)
const range = ref<Range>(RANGES[0])
const pending = ref<Range | null>(null)
const nodes = ref<FlowNode[]>([])
const flows = ref<Flow[]>([])
const hourly = ref(false)
const loaded = ref(false)

async function load(r: Range = range.value) {
  pending.value = r
  try {
    const midnight = startOfToday()
    const start = new Date(midnight.getTime() - r.days * 24 * 3600_000)
    const resp = await fetchEnergy(start, r.untilNow ? undefined : midnight)
    nodes.value = (resp.nodes ?? []).map(n => ({ ...n, label: backendText(n.label) }))
    flows.value = resp.flows ?? []
    hourly.value = resp.resolution === '1h'
    range.value = r
  } finally {
    pending.value = null
    loaded.value = true
  }
}
onMounted(() => load())
usePolling(() => { if (range.value.untilNow) load() }, 5 * 60_000, { immediate: false })
</script>

<template>
  <section class="panel full" :aria-label="$t('savings.flows.aria')" data-testid="energy-flows">
    <div class="panel-head flows-head">
      <h2>{{ $t('savings.flows.title') }} <InfoHint>
        <p>{{ $t('savings.flows.sub') }}</p>
        <p v-if="hourly && flows.length" data-testid="flows-hourly">{{ $t('savings.flows.hourly') }}</p>
      </InfoHint></h2>
      <span class="ev-actions-spacer" />
      <RangeButtons :ranges="ranges" :active="shown(pending ?? range)" @pick="load" />
    </div>
    <EnergyBars v-if="flows.length" :nodes="nodes" :flows="flows" />
    <p v-else class="text-muted-foreground py-8 text-center text-sm">{{ loaded ? $t('savings.flows.none') : $t('savings.flows.loading') }}</p>
  </section>
</template>

<style scoped>
.flows-head { flex-wrap: wrap; row-gap: 6px; }
.flows-head :deep(.range-btns) { margin-bottom: 0; }
</style>
