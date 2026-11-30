<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchHistory } from '../api.js'
import { deviceLink } from '../lib/deviceLinks'
import { fmt, fmtKwh, fmtPower } from '../lib/format'
import { plotTime } from '../lib/plotTime'
import { stack, stackTraces } from '../lib/stack'
import PlotlyChart from './PlotlyChart.js'
import RangeButtons from './RangeButtons.vue'

// What a group of devices consumed, all in one chart, and each device's
// share of it.  Short ranges come in 5-minute steps, long ones per hour.
const props = defineProps<{
  devices: { device_id: string, label?: string, category?: string | null }[]
}>()

interface Row { t: string, power_w: number | null, pos_w: number | null }
interface Range { label: string, hours: number, tickformat: string }
const RANGES: Range[] = [
  { label: '24 h', hours: 24, tickformat: '%H:%M' },
  { label: '3 d', hours: 72, tickformat: '%d.%m. %H:%M' },
  { label: '14 d', hours: 336, tickformat: '%d.%m.' },
  { label: '90 d', hours: 2160, tickformat: '%d.%m.' },
]

const range = ref<Range>(RANGES[0])
const pending = ref<Range | null>(null)
const measurements = ref<Record<string, Row[]>>({})
const derived = ref<string[]>([])
const bucketMinutes = ref(5)
const loaded = ref(false)
let request = 0
let timer: ReturnType<typeof setInterval> | undefined

const ids = computed(() => props.devices.map(d => d.device_id))
async function load(r: Range = range.value) {
  if (!ids.value.length) return
  const mine = ++request
  pending.value = r
  try {
    const resp = await fetchHistory(r.hours, ids.value)
    if (mine !== request) return // a newer click won
    measurements.value = resp.measurements ?? {}
    derived.value = resp.derived ?? []
    bucketMinutes.value = resp.bucket_minutes ?? 5
    range.value = r
  } catch { /* keep what is shown */ }
  if (mine === request) pending.value = null
  loaded.value = true
}
onMounted(() => { load(); timer = setInterval(() => load(), 5 * 60_000) })
onUnmounted(() => clearInterval(timer))
watch(() => ids.value.join(','), () => load())

// Every device on the same steps: a device that recorded nothing in a step drew nothing.
const times = computed(() => [...new Set(Object.values(measurements.value).flatMap(rows => rows.map(r => r.t)))]
  .sort((a, b) => new Date(a).getTime() - new Date(b).getTime()))
const all = computed(() => {
  const hours = bucketMinutes.value / 60
  return props.devices.map((d) => {
    const at = new Map((measurements.value[d.device_id] ?? []).map(r => [r.t, Math.max(r.pos_w ?? r.power_w ?? 0, 0) / 1000]))
    const kw = times.value.map(t => at.get(t) ?? 0)
    return {
      id: d.device_id, label: d.label ?? d.device_id, kw,
      kwh: kw.reduce((a, v) => a + v, 0) * hours, peak_w: Math.max(0, ...kw) * 1000,
    }
  }).sort((a, b) => b.kwh - a.kwh)
})
const total = computed(() => all.value.reduce((a, s) => a + s.kwh, 0))
const stacked = computed(() => stack(all.value))
const colorOf = (id: string) => stacked.value.shown.find(s => s.id === id)?.color ?? null
const traces = computed(() => (total.value > 0.0005
  ? stackTraces(times.value.map(plotTime), stacked.value, '%{x|%d.%m. %H:%M}') : []))
const layout = computed(() => ({
  xaxis: { type: 'date', tickformat: range.value.tickformat },
  yaxis: { title: 'kW', rangemode: 'tozero' },
  showlegend: false,
}))
const share = (kwh: number) => (total.value > 0 ? kwh / total.value * 100 : 0)
const linkOf = (id: string) => deviceLink(props.devices.find(d => d.device_id === id) ?? { device_id: id })
const derivedLabels = computed(() => props.devices.filter(d => derived.value.includes(d.device_id)).map(d => d.label ?? d.device_id))
</script>

<template>
  <div class="full panel" data-testid="purpose-history">
    <div class="panel-head">
      <h3>Measured consumption</h3>
      <span v-if="loaded" class="link-row-sub">
        Consumed <b class="text-foreground tabular-nums">{{ fmtKwh(total) }}</b>
      </span>
      <span class="ev-actions-spacer" />
      <RangeButtons :ranges="RANGES" :active="pending ?? range" @pick="load" />
    </div>
    <PlotlyChart v-if="traces.length" :traces="traces" :layout="layout" height="260px" />
    <p v-else class="text-muted-foreground py-6 text-sm">
      {{ loaded ? 'Nothing recorded in this range yet.' : 'Loading…' }}
    </p>
    <div v-if="loaded" class="link-list stat-list">
      <RouterLink v-for="s in all" :key="s.id" :to="linkOf(s.id)" class="link-row" data-testid="history-row">
        <span class="swatch" :style="{ background: colorOf(s.id) ?? 'var(--series-neutral)' }" />
        <span class="link-row-main">
          {{ s.label }}
          <span v-if="s.kwh > 0.0005" class="link-row-sub">· peak {{ fmtPower(s.peak_w) }}</span>
        </span>
        <span class="link-row-sub tabular-nums">{{ fmt(share(s.kwh), 0) }} %</span>
        <span class="link-row-value stat-kwh">{{ fmtKwh(s.kwh) }}</span>
      </RouterLink>
    </div>
    <p v-if="derivedLabels.length" class="panel-hint stat-hint" data-testid="history-derived">
      {{ derivedLabels.join(', ') }}: no meter of its own. Shown is what is left of the measured consumption after
      the consumers with their own meter, per hour, from Home Assistant.
    </p>
    <p class="chart-hint">
      {{ bucketMinutes === 5 ? '5-minute averages' : 'Hourly averages' }}. Drag to move in time, pinch or
      Ctrl + scroll to zoom, double-click to see everything.
    </p>
  </div>
</template>
