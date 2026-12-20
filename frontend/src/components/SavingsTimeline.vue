<script setup lang="ts">
import type { Lane, LaneKind } from '../lib/savings'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchSavingsTimeline } from '../api.js'
import { planVersion } from '../composables/useStatus.js'
import { chosenProfile } from '../lib/savingsProfile'
import { chooseRange, savingsRange, SAVINGS_RANGES } from '../lib/savingsRange'
import type { Range } from '../lib/savingsRange'
import { isDark } from '../composables/useTheme'
import { series, withAlpha } from '../lib/chartTheme'
import { colours } from '../lib/colors'
import type { GroupKey } from '../lib/colors'
import { fmtEur } from '../lib/format'
import { plotTime } from '../lib/plotTime'
import { changeBars, eurTickFormat, hourlyFor, LANES, laneTitle, nowLabel, openWords, signed, splitAtZero } from '../lib/savings'
import { laneLayout } from '../lib/timeline/build'
import InfoHint from './InfoHint.vue'
import PlotlyChart from './PlotlyChart.js'
import RangeButtons from './RangeButtons.vue'

// The savings timeline: the settled saving as a line up to now, its change
// per day or hour as bars in a lane of their own, the money held for later
// (paid by one house before the other, not yet booked) in a lane per kind of
// controlled device, each on its own € scale and shown also when nothing is
// open, and the import price in a quiet strip that runs on into the active
// plan's prices; nothing else is forecast.  Every lane has its title in a
// row of its own above it; the cars' row names each car with its colour.
// *groups*: the savings groups to show (ids as in /api/savings `groups`), all
// by default.  A lane draws a step line per battery group, car or device
// over the kind's total as a quiet area.
const props = withDefaults(defineProps<{ groups?: string[] | null }>(), { groups: null })

interface Timeline {
  start: string
  now: string
  days: number
  step_minutes: number
  t: string[]
  saved: number[]
  price: (number | null)[]
  plan: { t: string[], price: (number | null)[] }
  lanes: Lane[]
  /** The comparison profile's first recorded slot: no data before it. */
  since?: string | null
}

/** The days of the window the data on screen is of. */
const shownDays = ref<number | null>(null)
const data = ref<Timeline | null>(null)
const loaded = ref(false)
/** The span of time shown after a zoom (ms); null: the whole window. */
const span = ref<number | null>(null)
let request = 0
let timer: ReturnType<typeof setInterval> | undefined

async function load() {
  const mine = ++request
  const days = savingsRange.value.days
  try {
    const resp = await fetchSavingsTimeline(days, props.groups) as Timeline
    if (mine !== request) return
    if (days !== shownDays.value) span.value = null
    data.value = resp
    shownDays.value = days
  } catch {
    /* keep what is shown */
  }
  loaded.value = true
}
onMounted(() => { load(); timer = setInterval(() => load(), 5 * 60_000) })
onUnmounted(() => clearInterval(timer))
watch(planVersion, () => load())
watch([chosenProfile, savingsRange], () => load())
watch(() => (props.groups ?? []).join(','), () => load())

const ms = (iso: string) => new Date(iso).getTime()
/** The window starts before the profile has data: say so, never show another profile's. */
const noDataBefore = computed(() => {
  const d = data.value
  if (!d) return null
  if (!d.since) return 'No data for this profile yet.'
  const first = d.start ?? d.t[0]
  if (first == null || ms(d.since) <= ms(first)) return null
  const at = new Date(d.since).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
  return `No data for this profile before ${at}.`
})
/** The whole window: its start to where the plan's prices end. */
const wholeSpan = computed(() => {
  const d = data.value
  if (!d) return 0
  const end = d.plan.t.at(-1) ?? d.t.at(-1) ?? d.now
  return ms(end) - ms(d.start)
})
const hourly = computed(() => hourlyFor(span.value ?? wholeSpan.value))

/** Lane heights (px): the saved line, its change as bars, one per held kind,
 *  then the price; and the row above each lane for its title. */
const SAVED_PX = 200
const BARS_PX = 72
const LANE_PX = 84
const PRICE_PX = 56
const TITLE_PX = 30
const LEFT_PX = 52
/** Room below the plot for the two lines of the time axis (more than the
 *  frame's own, so the axis never pushes the lanes away from their titles). */
const BOTTOM_PX = 48

const bars = computed(() => {
  const d = data.value
  return d ? changeBars(d.t, d.saved, [], [], hourly.value) : []
})
const barLane = computed(() => bars.value.length > 0)

/** A narrow screen (a phone): the cars' names get a line of their own
 *  under the lane's title, and the lane the room for it. */
const NARROW = '(max-width: 600px)'
const LEGEND_PX = 18
const narrow = ref(typeof matchMedia === 'function' && matchMedia(NARROW).matches)
const onNarrow = (e: MediaQueryListEvent) => { narrow.value = e.matches }
onMounted(() => matchMedia(NARROW).addEventListener('change', onNarrow))
onUnmounted(() => matchMedia(NARROW).removeEventListener('change', onNarrow))

interface Row { key: string, title: string, info: string | null, px: number, lane?: Lane, head?: number }
/** The lanes from the top down; row *i* is on y-axis *i* + 1. */
const rows = computed<Row[]>(() => {
  const d = data.value
  if (!d) return []
  return [
    { key: 'saved', title: 'Saved', info: null, px: SAVED_PX },
    ...(barLane.value
      ? [{ key: 'change', title: `Change per ${hourly.value ? 'hour' : 'day'}`, info: null, px: BARS_PX }]
      : []),
    ...d.lanes.map((lane) => {
      const head = lane.kind === 'car' && narrow.value ? LEGEND_PX : 0
      return { key: lane.kind, title: laneTitle(lane.kind), info: LANES[lane.kind].info, px: LANE_PX + head, lane, head }
    }),
  ]
})
const yRef = (i: number) => (i === 0 ? 'y' : `y${i + 1}`)
const yKey = (i: number) => (i === 0 ? 'yaxis' : `yaxis${i + 1}`)
const shape = computed(() => {
  const s = laneLayout(rows.value.map(r => r.px), true, true, PRICE_PX, TITLE_PX)
  const plot = s.height - s.margin.t - s.margin.b
  return {
    ...s, height: s.height - s.margin.b + BOTTOM_PX, margin: { ...s.margin, b: BOTTOM_PX },
    /** Where each lane's title row starts (share of the plot), above what the lane's head takes. */
    tops: s.lanes.map(l => l[1]),
    lanes: s.lanes.map((l, i) => [l[0], l[1] - (rows.value[i].head ?? 0) / plot] as [number, number]),
  }
})

const nowX = computed(() => (data.value?.t.length ? plotTime(data.value.t.at(-1)!) : null))
/** Which side of the "now" line its labels stand on: the left when the line
 *  is near the right edge, so they stay inside the plot. */
const nowSide = computed(() => {
  const d = data.value
  if (!d?.t.length || !wholeSpan.value) return 'right'
  return (ms(d.t.at(-1)!) - ms(d.start)) / wholeSpan.value > 0.6 ? 'left' : 'right'
})

/** The group of a lane's kind: its devices without a colour of their own take its colour. */
const KIND_GROUP: Record<LaneKind, GroupKey> = { batteries: 'battery', car: 'car', device: 'heating' }
/** A lane's series with the colour and the name each is drawn with: the
 *  device's own colour (lib/colors), the batteries together their group's. */
function drawn(lane: Lane) {
  const r = colours()
  return lane.series.map(s => ({
    s,
    colour: r.device(s.id, KIND_GROUP[lane.kind]),
    label: lane.series.length > 1 || lane.kind !== 'batteries' ? s.label : 'Batteries',
  }))
}

const traces = computed(() => {
  const d = data.value
  if (!d) return []
  const c = series()
  const out: Record<string, unknown>[] = []
  // The label's words are made here, per point, rounded as the page rounds:
  // € to cents, kWh and ct to one decimal.
  const hover = (texts: (string | null)[]) =>
    ({ hovertext: texts.map(t => t ?? ''), hovertemplate: '%{hovertext}<extra></extra>' })
  const eur = (name: string, ys: (number | null)[]) => ys.map(v => (v == null ? null : `${name} ${signed(v, 2)} €`))
  // Change bars: per day, per hour when the span shown is short, in their own lane.
  if (bars.value.length) {
    const mine = bars.value
    const colour = (v: number) => (v >= 0 ? c.saving : c.import)
    out.push({
      type: 'bar', name: 'Change', yaxis: yRef(1),
      x: mine.map(b => plotTime(new Date((b.start.getTime() + b.end.getTime()) / 2).toISOString())),
      width: mine.map(b => (b.end.getTime() - b.start.getTime()) * 0.86),
      y: mine.map(b => b.change),
      marker: { color: mine.map(b => withAlpha(colour(b.change), 0.28)) },
      ...hover(mine.map(b => `${signed(b.change, 2)} € ${hourly.value ? 'this hour' : 'this day'}`)),
    })
  }
  // The saved line: green above zero, red below; up to now only.
  const split = splitAtZero(d.t.map(ms), d.saved)
  const sx = split.x.map(v => plotTime(new Date(v).toISOString()))
  for (const [ys, colour] of [[split.above, c.saving], [split.below, c.import]] as const) {
    if (!ys.some(v => v != null && v !== 0)) continue
    out.push({
      type: 'scatter', mode: 'lines', name: 'Saved', yaxis: 'y', x: sx, y: ys,
      line: { color: colour, width: 2.5 }, connectgaps: false, showlegend: false,
      ...hover(eur('Saved', ys)),
    })
  }
  // A line at zero for a window without any change keeps the axis.
  if (!out.some(t => t.type === 'scatter')) {
    out.push({ type: 'scatter', mode: 'lines', name: 'Saved', yaxis: 'y', x: d.t.map(plotTime), y: d.t.map(() => 0),
               line: { color: c.neutral, width: 2 }, ...hover(d.t.map(() => 'Saved 0.00 €')) })
  }
  // Held for later: one lane per kind, in €.  Its crosshair: per battery
  // group, car or device the money, who paid first, the kWh, a device's
  // own difference and since when.
  // The kind's total as a quiet area behind, a step line per battery
  // group, car or device in front.
  const x = d.t.map(plotTime)
  rows.value.forEach((row, i) => {
    if (!row.lane) return
    const lane = row.lane
    const yaxis = yRef(i)
    out.push({
      type: 'scatter', mode: 'lines', name: `${laneTitle(lane.kind)} (total)`, yaxis, x, y: lane.eur,
      line: { width: 0, shape: 'hv' }, fill: 'tozeroy', fillcolor: withAlpha(c.neutral, 0.16),
      showlegend: false, hoverinfo: 'skip',
    })
    for (const { s, colour, label } of drawn(lane)) {
      out.push({
        type: 'scatter', mode: 'lines', name: label, yaxis, x, y: s.eur,
        line: { color: colour, width: 1.8, shape: 'hv' }, showlegend: false,
        ...hover(s.eur.map((_, k) => openWords(s, k, label))),
      })
    }
  })
  // The price, quiet, in ct/kWh.
  const prices = [...d.price, ...d.plan.price].map(v => (v == null ? null : v * 100))
  out.push({
    type: 'scatter', mode: 'lines', name: PRICE, yaxis: yRef(rows.value.length),
    x: [...d.t, ...d.plan.t].map(plotTime),
    y: prices,
    line: { color: withAlpha(c.neutral, 0.9), width: 1.2, shape: 'hv' }, showlegend: false,
    ...hover(prices.map(v => (v == null ? null : `Price ${v.toFixed(1)} ct/kWh`))),
  })
  return out
})
const PRICE = 'Import price'

/** A small lane's range: zero and every value, with room above and below. */
function padded(values: number[]): [number, number] {
  const lo = Math.min(0, ...values)
  const hi = Math.max(0, ...values)
  if (hi - lo < 0.01) return [-1, 1]
  const pad = (hi - lo) * 0.15
  return [lo - pad, hi + pad]
}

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
    margin: { ...s.margin, l: LEFT_PX, r: 18 },
    // As the Home timeline reads: the nearest point, on an opaque label.
    hovermode: 'closest',
    hoverdistance: 40,
    hoverlabel: {
      bgcolor: isDark.value ? '#1f2430' : '#ffffff', bordercolor: isDark.value ? '#4a5266' : '#c3c8d6',
      font: { size: 12, color: isDark.value ? '#e8eaf0' : '#1a1f2b' },
    },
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
      anchor: yRef(rows.value.length),
    },
  }
  rows.value.forEach((row, i) => {
    const eur = row.key === 'saved' ? d.saved
      : row.key === 'change' ? bars.value.map(b => b.change)
        : [...(row.lane?.eur ?? []), ...(row.lane?.series.flatMap(x => x.eur) ?? [])]
    // The small lanes keep zero off their edges (its label would stand in
    // the next lane's title row); one with nothing open a scale around zero.
    out[yKey(i)] = axis(s.lanes[i], {
      title: { text: '€', standoff: 4 }, tickformat: eurTickFormat(eur),
      ...(row.key === 'saved' ? {} : { nticks: 2, range: padded(eur) }),
    })
  })
  out[yKey(rows.value.length)] = axis(s.price!, { title: { text: 'ct', standoff: 4 }, zeroline: false, nticks: 2 })
  // Now: a line through every lane, and each lane's value there, inside the
  // plot on the side of the line that has room.
  const annotations: Record<string, unknown>[] = []
  if (nowX.value) {
    out.shapes = [{ type: 'line', xref: 'x', yref: 'paper', x0: nowX.value, x1: nowX.value, y0: 0, y1: 1,
                    line: { color: c.neutral, width: 1, dash: 'dash' } }]
    const left = nowSide.value === 'left'
    const at = (onLeft: boolean) => ({ showarrow: false, xanchor: onLeft ? 'right' : 'left', xshift: onLeft ? -4 : 4 })
    const side = at(left)
    const last = d.saved.at(-1) ?? 0
    // The saved figure stands clear of its own line: above a rising line on
    // its left, above a falling one on its right (below zero the other way).
    const rising = last >= (d.saved.at(-9) ?? d.saved[0] ?? 0)
    const frac = wholeSpan.value ? (ms(d.t.at(-1)!) - ms(d.start)) / wholeSpan.value : 1
    const savedLeft = frac < 0.25 ? false : frac > 0.8 ? true : (last >= 0) === rising
    annotations.push({ x: nowX.value, y: last, xref: 'x', yref: 'y', text: `<b>${fmtEur(last, true)}</b>`,
                       ...at(savedLeft), yanchor: last >= 0 ? 'bottom' : 'top', yshift: last >= 0 ? 6 : -6,
                       font: { color: last < 0 ? c.import : c.saving, size: 12 } })
    rows.value.forEach((row, i) => {
      if (!row.lane) return
      annotations.push({ x: nowX.value, y: 1, xref: 'x', yref: `${yRef(i)} domain`,
                         text: `<b>${nowLabel(row.lane)}</b>`,
                         ...side, yanchor: 'top', font: { size: 11 } })
    })
  }
  out.annotations = annotations
  return out
})

/** Each lane's title with its (i) and, for the cars, their names and
 *  colours, in the row above its lane. */
const titles = computed(() => {
  const d = data.value
  if (!d) return []
  const s = shape.value
  const plot = s.height - s.margin.t - s.margin.b
  const top = (edge: number) => `${s.margin.t + (1 - edge) * plot - TITLE_PX + 2}px`
  return [
    ...rows.value.map((row, i) => ({
      key: row.key, title: row.title, info: row.info, top: top(s.tops[i]),
      legend: row.lane?.kind === 'car'
        ? drawn(row.lane).map(x => ({ id: x.s.id, label: x.label, colour: x.colour })) : [],
    })),
    { key: 'price', title: PRICE, info: null as string | null, top: top(s.price![1]), legend: [] },
  ]
})

</script>

<template>
  <div class="savings-timeline" data-testid="savings-timeline">
    <RangeButtons :ranges="SAVINGS_RANGES" :active="savingsRange" @pick="(r: Range) => chooseRange(r)" />
    <p v-if="noDataBefore" class="panel-hint" style="margin:6px 0 0" data-testid="savings-no-data-before">{{ noDataBefore }}</p>
    <div v-if="data" class="savings-timeline-chart">
      <div v-for="t in titles" :key="t.key" class="lane-title" :style="{ top: t.top }"
           :data-testid="`savings-lane-${t.key}`">
        <span class="lane-title-text">{{ t.title }}</span>
        <InfoHint v-if="t.info" :label="`About ${t.title}`">{{ t.info }}</InfoHint>
        <span v-if="t.legend.length" class="lane-legend" data-testid="savings-car-legend">
          <span v-for="car in t.legend" :key="car.id" class="lane-legend-item" :data-id="car.id" :data-colour="car.colour">
            <span class="lane-legend-swatch" :style="{ background: car.colour }" />{{ car.label }}
          </span>
        </span>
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
  position: absolute; left: 52px; right: 18px; z-index: 1; height: 24px; font-size: .78rem; font-weight: 600;
  color: var(--muted-foreground); display: flex; align-items: center; gap: 2px; pointer-events: none;
  white-space: nowrap;
}
.lane-title > * { pointer-events: auto; }
.lane-legend { display: flex; gap: 10px; margin-left: 8px; min-width: 0; overflow: hidden; font-weight: 500; }
/* A narrow screen has no room next to the title: the cars go on a line of
   their own, at the top of their lane. */
@media (max-width: 600px) {
  .lane-title { flex-wrap: wrap; height: auto; row-gap: 2px; }
  .lane-legend { flex-basis: 100%; margin-left: 0; font-size: .72rem; }
}
.lane-legend-item { display: inline-flex; align-items: center; gap: 4px; color: var(--foreground); }
.lane-legend-swatch { display: inline-block; width: 10px; height: 3px; border-radius: 2px; flex: none; }
</style>
