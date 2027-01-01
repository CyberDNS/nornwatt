<script setup lang="ts">
import type { SavingsTimelineResponse } from '../../api'
import type { DeviceColour } from '../../lib/savings/timelineChart'
import type { Range } from '../../lib/savingsRange'
import { useMediaQuery } from '@vueuse/core'
import { computed, ref, watch } from 'vue'
import { fetchSavingsTimeline } from '../../api'
import { usePolling } from '../../composables/usePolling'
import { isDark } from '../../composables/useTheme'
import { series } from '../../lib/chartTheme'
import { fmtDateTime } from '../../lib/format'
import { changeBars, hourlyFor } from '../../lib/savings'
import {
  drawnSeries, priceTitle, savedWait, timelineLayout, timelineRows, timelineShape, timelineTraces, TITLE_PX, wholeSpan,
} from '../../lib/savings/timelineChart'
import { SAVINGS_RANGES } from '../../lib/savingsRange'
import { colours } from '../../stores/appearance'
import { chosenProfile } from '../../stores/savingsProfile'
import { chooseRange, savingsRange } from '../../stores/savingsRange'
import { planVersion } from '../../stores/status'
import InfoHint from '../InfoHint.vue'
import { t } from '../../i18n'
import PlotlyChart from '../PlotlyChart'
import RangeButtons from '../RangeButtons.vue'

// The savings timeline: the settled saving as a line up to now, its change
// per day or hour as bars in a lane of their own, the money held for later
// (paid by one house before the other, not yet booked) in a lane per kind of
// controlled device, each on its own money scale and shown also when nothing is
// open, and the import price in a quiet strip that runs on into the active
// plan's prices; nothing else is forecast.  Every lane has its title in a
// row of its own above it; the cars' row names each car with its colour.
// *groups*: the savings groups to show (ids as in /api/savings `groups`), all
// by default.  A lane draws a step line per battery group, car or device
// over the kind's total as a quiet area.  The chart itself is built in
// lib/savings/timelineChart.
const props = withDefaults(defineProps<{ groups?: string[] | null }>(), { groups: null })

/** The days of the window the data on screen is of (data-days: the browser tests wait for it). */
const shownDays = ref<number | null>(null)
const data = ref<SavingsTimelineResponse | null>(null)
const loaded = ref(false)
/** The span of time shown after a zoom (ms); null: the whole window. */
const span = ref<number | null>(null)
let request = 0

async function load() {
  const mine = ++request
  const days = savingsRange.value.days
  try {
    const resp = await fetchSavingsTimeline(days, props.groups, chosenProfile.value)
    if (mine !== request) return
    if (days !== shownDays.value) span.value = null
    data.value = resp
    shownDays.value = days
  } catch {
    /* keep what is shown */
  }
  loaded.value = true
}
usePolling(() => load(), 5 * 60_000)
watch(planVersion, () => load())
watch([chosenProfile, savingsRange], () => load())
watch(() => (props.groups ?? []).join(','), () => load())

const ms = (iso: string) => new Date(iso).getTime()
/** The window starts before the profile has data: say so, never show another profile's. */
const noDataBefore = computed(() => {
  const d = data.value
  // Nothing measured yet: the saved lane says so itself.
  if (!d || savedWait(d)) return null
  if (!d.since) return t('savings.timeline.noData')
  const first = d.start ?? d.t[0]
  if (first == null || ms(d.since) <= ms(first)) return null
  const at = fmtDateTime(d.since)
  return t('savings.timeline.noDataBefore', { at })
})
const hourly = computed(() => hourlyFor(span.value ?? wholeSpan(data.value)))

const bars = computed(() => {
  const d = data.value
  // No change bars before anything is measured.
  return d && !savedWait(d) ? changeBars(d.t, d.saved, [], [], hourly.value) : []
})

/** A narrow screen (a phone): the cars' names get a line of their own
 *  under the lane's title, and the lane the room for it. */
const narrow = useMediaQuery('(max-width: 600px)')

const rows = computed(() => (data.value ? timelineRows(data.value, bars.value.length > 0, hourly.value, narrow.value) : []))
const shape = computed(() => timelineShape(rows.value))
/** A device's colour now (lib/colors). */
const colourOf: DeviceColour = (id, group) => colours().device(id, group)

const traces = computed(() => (data.value
  ? timelineTraces(data.value, rows.value, bars.value, hourly.value, series(), colourOf)
  : []))
const layout = computed(() => (data.value
  ? timelineLayout(data.value, rows.value, shape.value, bars.value, series(), isDark.value)
  : {}))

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
        ? drawnSeries(row.lane, colourOf).map(x => ({ id: x.s.id, label: x.label, colour: x.colour })) : [],
    })),
    { key: 'price', title: priceTitle(), info: null as string | null, top: top(s.price![1]), legend: [] },
  ]
})
</script>

<template>
  <div class="savings-timeline" data-testid="savings-timeline" :data-days="shownDays ?? undefined">
    <RangeButtons :ranges="SAVINGS_RANGES" :active="savingsRange" @pick="(r: Range) => chooseRange(r)" />
    <p v-if="noDataBefore" class="panel-hint" style="margin:6px 0 0" data-testid="savings-no-data-before">{{ noDataBefore }}</p>
    <div v-if="data" class="savings-timeline-chart">
      <div v-for="t in titles" :key="t.key" class="lane-title" :style="{ top: t.top }"
           :data-testid="`savings-lane-${t.key}`">
        <span class="lane-title-text">{{ t.title }}</span>
        <InfoHint v-if="t.info" :label="$t('savings.about', { name: t.title })">{{ t.info }}</InfoHint>
        <span v-if="t.legend.length" class="lane-legend" data-testid="savings-car-legend">
          <span v-for="car in t.legend" :key="car.id" class="lane-legend-item" :data-id="car.id" :data-colour="car.colour">
            <span class="lane-legend-swatch" :style="{ background: car.colour }" />{{ car.label }}
          </span>
        </span>
      </div>
      <PlotlyChart :traces="traces" :layout="layout" :height="`${shape.height}px`" :zoom-key="shownDays"
                   @xspan="(v: number) => (span = v)" />
    </div>
    <p v-else-if="loaded" class="panel-hint">{{ $t('savings.noneYet') }}</p>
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
