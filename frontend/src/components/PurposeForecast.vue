<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchForecast } from '../api.js'
import { planVersion } from '../composables/useStatus.js'
import { deviceLink } from '../lib/deviceLinks'
import { fmtKwh } from '../lib/format'
import { plotTime } from '../lib/plotTime'
import { stack, stackTraces } from '../lib/stack'
import PlotlyChart from './PlotlyChart.js'

// What a group of devices is expected to consume over the plan's horizon,
// all in one chart: the forecast of each device that is only measured, and
// the planned power of each device Nornwatt runs.
/* eslint-disable @typescript-eslint/no-explicit-any */
const props = defineProps<{
  devices: { device_id: string, label?: string, category?: string | null }[]
  /** The planned devices among them (/api/controllable), with their steps. */
  planned: any[]
}>()

const forecast = ref<any | null>(null)
const loaded = ref(false)
let timer: ReturnType<typeof setInterval> | undefined
async function load() {
  try { forecast.value = await fetchForecast() } catch { /* keep the last forecast */ }
  loaded.value = true
}
onMounted(() => { load(); timer = setInterval(load, 5 * 60_000) })
onUnmounted(() => clearInterval(timer))
watch(planVersion, load)

const timestamps = computed<string[]>(() => forecast.value?.timestamps ?? [])
const stepHours = computed(() => (forecast.value?.step_minutes ?? 15) / 60)
const horizonHours = computed(() => Math.round(timestamps.value.length * stepHours.value))

const all = computed(() => {
  const at = new Map(timestamps.value.map((t, i) => [new Date(t).getTime(), i]))
  const kwh = (kw: number[]) => kw.reduce((a, v) => a + (v ?? 0), 0) * stepHours.value
  const out: { id: string, label: string, kw: number[], kwh: number, planned: boolean }[] = []
  for (const d of props.devices) {
    const plan = props.planned.find(p => p.device_id === d.device_id)
    const fc = (forecast.value?.consumption_by_device ?? []).find((f: any) => f.device_id === d.device_id)
    let kw: number[] | null = null
    if (plan) {
      kw = timestamps.value.map(() => 0)
      for (const s of plan.plan?.steps ?? []) {
        const i = at.get(new Date(s.ts).getTime())
        if (i != null) kw[i] = Math.max(s.planned_kw ?? 0, 0)
      }
    } else if (fc) {
      kw = timestamps.value.map((_, i) => Math.max(fc.kw[i] ?? 0, 0))
    }
    if (kw) out.push({ id: d.device_id, label: d.label ?? d.device_id, kw, kwh: kwh(kw), planned: !!plan })
  }
  return out.sort((a, b) => b.kwh - a.kwh)
})
/** Devices that are neither planned nor forecast. */
const without = computed(() => props.devices.filter(d => !all.value.some(s => s.id === d.device_id)))
const total = computed(() => all.value.reduce((a, s) => a + s.kwh, 0))
const stacked = computed(() => stack(all.value))
const colorOf = (id: string) => stacked.value.shown.find(s => s.id === id)?.color ?? null
const traces = computed(() => (total.value > 0.0005
  ? stackTraces(timestamps.value.map(plotTime), stacked.value) : []))
const layout = computed(() => ({
  xaxis: { type: 'date', tickformat: '%H', tickangle: 0 },
  yaxis: { title: 'kW', rangemode: 'tozero' },
  showlegend: false,
}))
const linkOf = (id: string) => deviceLink(props.devices.find(d => d.device_id === id) ?? { device_id: id })
</script>

<template>
  <div class="full panel" data-testid="purpose-forecast">
    <div class="panel-head">
      <h3>Expected consumption</h3>
      <span v-if="all.length" class="link-row-sub">
        next {{ horizonHours }} h <b class="text-foreground tabular-nums">{{ fmtKwh(total) }}</b>
      </span>
    </div>
    <template v-if="all.length">
      <PlotlyChart v-if="traces.length" :traces="traces" :layout="layout" height="240px" />
      <div class="link-list stat-list">
        <RouterLink v-for="s in all" :key="s.id" :to="linkOf(s.id)" class="link-row" data-testid="forecast-row">
          <span class="swatch" :style="{ background: colorOf(s.id) ?? 'var(--series-neutral)' }" />
          <span class="link-row-main">
            {{ s.label }}
            <span class="link-row-sub">· {{ s.planned ? 'planned' : 'forecast' }}</span>
          </span>
          <span class="link-row-value">{{ fmtKwh(s.kwh) }}</span>
        </RouterLink>
      </div>
      <p v-if="without.length" class="panel-hint stat-hint">
        No forecast yet for {{ without.map(d => d.label ?? d.device_id).join(', ') }}: a consumer's forecast is
        learned from its own history, which takes a few days.
      </p>
    </template>
    <p v-else class="panel-hint" style="margin:0">
      {{ loaded ? 'None of these devices has a forecast or a plan yet. A consumer\'s forecast is learned from its own history, which takes a few days.' : 'Loading…' }}
    </p>
  </div>
</template>
