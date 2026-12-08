<script setup lang="ts">
import type { TimelineData, TimelineView } from '../lib/timeline/types'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchTimeline } from '../api.js'
import { planVersion } from '../composables/useStatus.js'
import { useTimelineView } from '../composables/useTimelineView'
import { series } from '../lib/chartTheme'
import { buildTimeline, chartHeight, chips } from '../lib/timeline/build'
import { seriesFor } from '../lib/timeline/series'
import PlotlyChart from './PlotlyChart.js'
import RangeButtons from './RangeButtons.vue'

// One device on one time axis: what was measured (full colour), now (a line),
// what the plan does next (lighter) and what its outlook expects (lightest,
// on estimated prices), with the price in a strip below.  The series come per
// device category (lib/timeline/series); this is the frame around them.
const props = defineProps<{
  deviceId: string
  category?: string | null
}>()

interface Range { label: string, view: TimelineView, title: string }
const RANGES: Range[] = [
  { label: 'Short', view: 'short', title: 'The last 12 hours and the plan' },
  { label: 'Mid', view: 'mid', title: 'The last 7 days, the plan and the outlook' },
  { label: 'Long', view: 'long', title: 'Energy per day over the last 12 months' },
]

const { view, setView } = useTimelineView()
const data = ref<TimelineData | null>(null)
const pending = ref<TimelineView | null>(null)
const loaded = ref(false)
/** Layers the user switched on or off (not kept across pages); the others
 *  are as their series say for the data shown. */
const on = ref<Record<string, boolean>>({})
let request = 0
let timer: ReturnType<typeof setInterval> | undefined

async function load(v: TimelineView = view.value) {
  const mine = ++request
  pending.value = v
  try {
    const resp = await fetchTimeline(props.deviceId, v) as TimelineData
    if (mine !== request) return // a newer click won
    data.value = resp
  } catch {
    /* keep what is shown */
  }
  if (mine === request) pending.value = null
  loaded.value = true
}
function pick(r: Range) {
  setView(r.view)
}
onMounted(() => { load(); timer = setInterval(() => load(), 5 * 60_000) })
onUnmounted(() => clearInterval(timer))
watch(view, v => load(v))
watch(planVersion, () => load())
watch(() => props.deviceId, () => { on.value = {}; data.value = null; loaded.value = false; load() })

const descriptors = computed(() => seriesFor(props.category))
const active = computed(() => RANGES.find(r => r.view === (pending.value ?? view.value)) ?? RANGES[0])
const shownView = computed(() => data.value?.view ?? view.value)

const chart = computed(() => {
  if (!data.value) return null
  return buildTimeline(data.value, descriptors.value, on.value,
    { category: props.category ?? null, colors: series() as unknown as Record<string, string> })
})
const layerChips = computed(() => (data.value ? chips(data.value, descriptors.value, on.value) : []))
function toggle(key: string) {
  on.value = { ...on.value, [key]: !(layerChips.value.find(c => c.key === key)?.on) }
}

const hasPrice = computed(() => chart.value?.shown.some(d => d.axis === 'price') ?? false)
const height = computed(() => `${chartHeight(hasPrice.value)}px`)
const hasOutlook = computed(() => (data.value?.outlook.length ?? 0) > 0 || (data.value?.price.outlook.length ?? 0) > 0)

const stepHint = computed(() => {
  const d = data.value
  if (!d) return ''
  if (d.view === 'long') return 'Energy per day.'
  if (d.derived) return 'Hourly values.'
  return d.view === 'short' ? '5-minute averages, the plan in its own steps.' : 'Hourly averages.'
})
</script>

<template>
  <div class="full panel device-timeline" data-testid="device-timeline" :data-view="shownView">
    <div class="panel-head">
      <h3>Timeline</h3>
      <span class="ev-actions-spacer" />
      <RangeButtons :ranges="RANGES" :active="active" @pick="pick" />
    </div>
    <div v-if="layerChips.length" class="timeline-chips" role="group" aria-label="Layers">
      <button
        v-for="c in layerChips" :key="c.key" type="button"
        :class="['timeline-chip', c.on ? 'on' : '']" :aria-pressed="c.on" :data-testid="'timeline-chip-' + c.key"
        @click="toggle(c.key)"
      >
        {{ c.label }}
      </button>
    </div>
    <PlotlyChart v-if="chart && chart.traces.length" :traces="chart.traces" :layout="chart.layout" :height="height" />
    <p v-else class="text-muted-foreground py-6 text-sm">
      {{ loaded ? 'Nothing recorded or planned in this range yet.' : 'Loading…' }}
    </p>
    <p v-if="data?.derived" class="panel-hint" data-testid="history-derived">
      This consumer has no meter of its own. Shown is what is left of the measured consumption after the
      consumers with their own meter, per hour, from Home Assistant.
    </p>
    <p class="chart-hint">
      <template v-if="shownView !== 'long'">
        Full colour: measured · lighter: plan<template v-if="hasOutlook"> · lightest: outlook, on estimated prices</template>.
      </template>
      {{ stepHint }} Drag to move in time, pinch or Ctrl + scroll to zoom, double-click to see everything.
    </p>
  </div>
</template>

<style scoped>
.device-timeline { margin-bottom: 22px; }
.timeline-chips { display: flex; flex-wrap: wrap; gap: 6px; margin: -2px 0 8px; }
.timeline-chip {
  padding: 2px 10px; border: 1px solid var(--border); border-radius: 999px; background: none;
  font-size: .76rem; font-weight: 500; color: var(--muted-foreground);
}
.timeline-chip:hover { background: var(--accent); color: var(--foreground); }
.timeline-chip.on { border-color: var(--primary); color: var(--foreground); background: var(--accent); }
.timeline-chip.on::before { content: '✓ '; }
</style>
