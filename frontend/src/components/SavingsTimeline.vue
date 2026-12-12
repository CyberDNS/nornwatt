<script setup lang="ts">
import type { LaneKind, LaneSeries } from '../lib/savings'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchSavingsTimeline } from '../api.js'
import { planVersion } from '../composables/useStatus.js'
import { colorway, series, withAlpha } from '../lib/chartTheme'
import { fmtEur } from '../lib/format'
import { plotTime } from '../lib/plotTime'
import { changeBars, hourlyFor, LANES, laneTitle, nowLabel, splitAtZero } from '../lib/savings'
import { laneLayout } from '../lib/timeline/build'
import InfoHint from './InfoHint.vue'
import PlotlyChart from './PlotlyChart.js'
import RangeButtons from './RangeButtons.vue'

// The savings timeline: the saved figure as a line over the window (solid up
// to now, dotted where the active plan continues it), its change per day or
// hour as bars, the energy held for later in a lane per kind of controlled
// device (each on its own kWh scale) and the import price in a quiet strip,
// all on one time axis with one crosshair.  *groups*: the savings groups to
// show (ids as in /api/savings `groups`), all by default.
const props = withDefaults(defineProps<{
  groups?: string[] | null
}>(), { groups: null })

interface Range { label: string, days: number }
const RANGES: Range[] = [
  { label: 'Today', days: 1 }, { label: '3 d', days: 3 }, { label: '7 d', days: 7 },
  { label: '30 d', days: 30 }, { label: '90 d', days: 90 }, { label: '1 y', days: 365 },
]

interface Lane { kind: LaneKind, series: LaneSeries[] }
interface Timeline {
  start: string
  now: string
  days: number
  step_minutes: number
  t: string[]
  saved: number[]
  price: (number | null)[]
  plan: { t: string[], saved: number[], price: (number | null)[] }
  lanes: Lane[]
}

const range = ref<Range>(RANGES[2])
const pending = ref<Range | null>(null)
const data = ref<Timeline | null>(null)
const loaded = ref(false)
/** The span of time shown after a zoom (ms); null: the whole window. */
const span = ref<number | null>(null)
let request = 0
let timer: ReturnType<typeof setInterval> | undefined

async function load(r: Range = range.value) {
  const mine = ++request
  pending.value = r
  try {
    const resp = await fetchSavingsTimeline(r.days, props.groups) as Timeline
    if (mine !== request) return
    if (r !== range.value) span.value = null
    data.value = resp
    range.value = r
  } catch {
    /* keep what is shown */
  }
  if (mine === request) pending.value = null
  loaded.value = true
}
onMounted(() => { load(); timer = setInterval(() => load(), 5 * 60_000) })
onUnmounted(() => clearInterval(timer))
watch(planVersion, () => load())
watch(() => (props.groups ?? []).join(','), () => load())

const ms = (iso: string) => new Date(iso).getTime()
/** The whole window: its start to where the plan ends. */
const wholeSpan = computed(() => {
  const d = data.value
  if (!d) return 0
  const end = d.plan.t.at(-1) ?? d.t.at(-1) ?? d.now
  return ms(end) - ms(d.start)
})
const hourly = computed(() => hourlyFor(span.value ?? wholeSpan.value))

/** Lane heights (px): the saved line, one per held kind, then the price. */
const SAVED_PX = 200
const LANE_PX = 84
const PRICE_PX = 56
const shape = computed(() => {
  const lanes = data.value?.lanes ?? []
  return laneLayout([SAVED_PX, ...lanes.map(() => LANE_PX)], true, true, PRICE_PX)
})

const nowX = computed(() => (data.value?.t.length ? plotTime(data.value.t.at(-1)!) : null))

const traces = computed(() => {
  const d = data.value
  if (!d) return []
  const c = series()
  const out: Record<string, unknown>[] = []
  // Change bars: per day, per hour when the span shown is short; the
  // plan's outlined.
  for (const plan of [false, true]) {
    const bars = changeBars(d.t, d.saved, d.plan.t, d.plan.saved, hourly.value).filter(b => b.plan === plan)
    if (!bars.length) continue
    const colour = (v: number) => (v >= 0 ? c.saving : c.import)
    out.push({
      type: 'bar', name: plan ? 'Change (plan)' : 'Change', yaxis: 'y',
      x: bars.map(b => plotTime(new Date((b.start.getTime() + b.end.getTime()) / 2).toISOString())),
      width: bars.map(b => (b.end.getTime() - b.start.getTime()) * 0.86),
      y: bars.map(b => b.change),
      marker: {
        color: bars.map(b => (plan ? 'rgba(0,0,0,0)' : withAlpha(colour(b.change), 0.28))),
        line: { color: bars.map(b => withAlpha(colour(b.change), plan ? 0.8 : 0)), width: plan ? 1.2 : 0 },
      },
      customdata: bars.map(b => `${hourly.value ? 'this hour' : 'this day'}${plan ? ', plan' : ''}`),
      hovertemplate: '%{y:+.2f} € %{customdata}<extra></extra>',
    })
  }
  // The saved line: green above zero, red below; dotted after now.
  const parts: [string[], number[], boolean][] = [
    [d.t, d.saved, false],
    [d.plan.t.length ? [d.t.at(-1)!, ...d.plan.t] : [], d.plan.t.length ? [d.saved.at(-1) ?? 0, ...d.plan.saved] : [], true],
  ]
  for (const [t, y, plan] of parts) {
    if (!t.length) continue
    const split = splitAtZero(t.map(ms), y)
    const x = split.x.map(v => plotTime(new Date(v).toISOString()))
    for (const [ys, colour] of [[split.above, c.saving], [split.below, c.import]] as const) {
      if (!ys.some(v => v != null && v !== 0)) continue
      out.push({
        type: 'scatter', mode: 'lines', name: plan ? 'Saved (plan)' : 'Saved', yaxis: 'y', x, y: ys,
        line: { color: colour, width: 2.5, dash: plan ? 'dot' : 'solid' },
        connectgaps: false, showlegend: false,
        hovertemplate: `Saved${plan ? ' (plan)' : ''} %{y:+.2f} €<extra></extra>`,
      })
    }
  }
  // A line at zero for a window without any change keeps the axis.
  if (!out.some(t => t.type === 'scatter')) {
    out.push({ type: 'scatter', mode: 'lines', yaxis: 'y', x: d.t.map(plotTime), y: d.t.map(() => 0),
               line: { color: c.neutral, width: 2 }, hovertemplate: 'Saved %{y:+.2f} €<extra></extra>' })
  }
  // Held for later: one lane per kind.
  const palette = colorway()
  const laneColour: Record<LaneKind, string> = { batteries: c.battery, car: c.car, device: c.heating }
  d.lanes.forEach((lane, i) => {
    const yaxis = `y${i + 2}`
    lane.series.forEach((s, j) => {
      const colour = lane.kind === 'car' && j > 0 ? palette[(j + 2) % palette.length] : laneColour[lane.kind]
      const unit = s.unit ? ` ${s.unit}` : ''
      const delta = (values?: (number | null)[]) => (values ?? []).map(v => (v == null ? '' : ` (${v > 0 ? '+' : ''}${v.toFixed(1)}${unit})`))
      const label = lane.series.length > 1 || lane.kind !== 'batteries' ? s.label : laneTitle(lane.kind)
      out.push({
        type: 'scatter', mode: 'lines', name: label, yaxis, x: d.t.map(plotTime), y: s.kwh,
        line: { color: colour, width: 1.8, shape: 'hv' }, fill: lane.series.length === 1 ? 'tozeroy' : 'none',
        fillcolor: withAlpha(colour, 0.12), customdata: delta(s.delta), showlegend: false,
        hovertemplate: `${label} %{y:+.2f} kWh%{customdata}<extra></extra>`,
      })
      if (s.plan_kwh.length) {
        out.push({
          type: 'scatter', mode: 'lines', name: `${label} (plan)`, yaxis,
          x: [d.t.at(-1)!, ...d.plan.t].map(plotTime), y: [s.kwh.at(-1) ?? 0, ...s.plan_kwh],
          line: { color: colour, width: 1.5, shape: 'hv', dash: 'dot' }, showlegend: false,
          customdata: ['', ...delta(s.plan_delta)],
          hovertemplate: `${label} (plan) %{y:+.2f} kWh%{customdata}<extra></extra>`,
        })
      }
    })
  })
  // The price, quiet, in ct/kWh.
  const priceAxis = `y${d.lanes.length + 2}`
  out.push({
    type: 'scatter', mode: 'lines', name: 'Import price', yaxis: priceAxis,
    x: [...d.t, ...d.plan.t].map(plotTime),
    y: [...d.price, ...d.plan.price].map(v => (v == null ? null : v * 100)),
    line: { color: withAlpha(c.neutral, 0.9), width: 1.2, shape: 'hv' }, showlegend: false,
    hovertemplate: 'Price %{y:.1f} ct/kWh<extra></extra>',
  })
  return out
})

const layout = computed(() => {
  const d = data.value
  if (!d) return {}
  const c = series()
  const s = shape.value
  const axis = (domain: [number, number], extra: Record<string, unknown> = {}) => ({
    domain, zeroline: true, ticks: '', nticks: 3, ...extra,
  })
  const out: Record<string, unknown> = {
    height: s.height,
    margin: { ...s.margin, l: 52, r: 18 },
    hovermode: 'x unified',
    barmode: 'overlay',
    showlegend: false,
    xaxis: {
      type: 'date', tickangle: 0, showspikes: true, spikemode: 'across', spikesnap: 'cursor',
      spikethickness: 1, spikedash: 'solid', spikecolor: c.neutral,
      tickformatstops: [
        { dtickrange: [null, 86_400_000], value: '%H:%M<br>%a %d.%m.' },
        { dtickrange: [86_400_000, null], value: '%a<br>%d.%m.' },
      ],
      range: [plotTime(d.start), plotTime(d.plan.t.at(-1) ?? d.t.at(-1) ?? d.now)],
      // The times along the bottom, below the price, not under the first lane.
      anchor: `y${d.lanes.length + 2}`,
    },
    yaxis: axis(s.lanes[0], { title: { text: '€', standoff: 4 }, tickformat: '.2f' }),
  }
  d.lanes.forEach((_, i) => {
    out[`yaxis${i + 2}`] = axis(s.lanes[i + 1], { title: { text: 'kWh', standoff: 4 } })
  })
  out[`yaxis${d.lanes.length + 2}`] = axis(s.price!, { title: { text: 'ct', standoff: 4 }, zeroline: false, nticks: 2 })
  // Now: a line through every lane, and each lane's value there.
  const annotations: Record<string, unknown>[] = []
  if (nowX.value) {
    out.shapes = [{ type: 'line', xref: 'x', yref: 'paper', x0: nowX.value, x1: nowX.value, y0: 0, y1: 1,
                    line: { color: c.neutral, width: 1, dash: 'dash' } }]
    const last = d.saved.at(-1) ?? 0
    annotations.push({ x: nowX.value, y: last, xref: 'x', yref: 'y', text: `<b>${fmtEur(last, true)}</b>`,
                       showarrow: false, xanchor: 'right', yanchor: last >= 0 ? 'bottom' : 'top', xshift: -4,
                       yshift: last >= 0 ? 6 : -6,
                       font: { color: last < 0 ? c.import : c.saving, size: 12 } })
    d.lanes.forEach((lane, i) => {
      // Above the lane, right of the now line: clear of the line itself.
      annotations.push({ x: nowX.value, y: 1, xref: 'x', yref: `y${i + 2} domain`,
                         text: `<b>${nowLabel(lane.kind, lane.series)}</b>`,
                         showarrow: false, xanchor: 'left', yanchor: 'bottom', xshift: 4, font: { size: 11 } })
    })
  }
  out.annotations = annotations
  return out
})

/** Each lane's title with its (i), placed over the chart at its lane. */
const titles = computed(() => {
  const d = data.value
  if (!d) return []
  const s = shape.value
  const plot = s.height - s.margin.t - s.margin.b
  const top = (domain: [number, number]) => `${s.margin.t + (1 - domain[1]) * plot - 22}px`
  return [
    { key: 'saved', title: 'Saved', info: null as string | null, top: top(s.lanes[0]) },
    ...d.lanes.map((lane, i) => ({
      key: lane.kind,
      title: laneTitle(lane.kind),
      info: LANES[lane.kind].info,
      top: top(s.lanes[i + 1]),
    })),
    { key: 'price', title: 'Import price', info: null, top: top(s.price!) },
  ]
})
const active = computed(() => pending.value ?? range.value)
</script>

<template>
  <div class="savings-timeline" data-testid="savings-timeline">
    <RangeButtons :ranges="RANGES" :active="active" @pick="(r: Range) => load(r)" />
    <div v-if="data" class="savings-timeline-chart">
      <div v-for="t in titles" :key="t.key" class="lane-title" :style="{ top: t.top }"
           :data-testid="`savings-lane-${t.key}`">
        {{ t.title }}<InfoHint v-if="t.info" :label="`About ${t.title}`">{{ t.info }}</InfoHint>
      </div>
      <PlotlyChart :traces="traces" :layout="layout" :height="`${shape.height}px`"
                   @xspan="(v: number) => (span = v)" />
    </div>
    <p v-else-if="loaded" class="panel-hint">No savings recorded yet.</p>
  </div>
</template>

<style scoped>
.savings-timeline-chart { position: relative; margin-top: 8px; }
.lane-title {
  position: absolute; left: 52px; z-index: 1; font-size: .78rem; font-weight: 600;
  color: var(--muted-foreground); display: flex; align-items: center; gap: 2px; pointer-events: auto;
}
</style>
