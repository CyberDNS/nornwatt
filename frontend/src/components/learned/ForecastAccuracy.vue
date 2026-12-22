<script setup lang="ts">
import type { AccuracyData, Metric } from '../../lib/forecastAccuracy'
import { computed } from 'vue'
import { series } from '../../lib/chartTheme'
import { colours } from '../../stores/appearance'
import {
  accuracyTraces, dailyTraces, deviationText, rangeText, unitOf,
} from '../../lib/forecastAccuracy'
import InfoHint from '../InfoHint.vue'
import PlotlyChart from '../PlotlyChart'

// One forecast against what happened (a section of the Learnings page): the
// chart of the last days, the forecast made `lead` days ahead next to it, and
// how far off that was on average.  Prices show the range the learned price
// forecast expected them in, and mark the hours outside it, per hour; solar
// and consumption per day.
const props = defineProps<{
  metric: Metric
  data: AccuracyData | null
  lead: number | null
}>()

const TEXT: Record<Metric, { title: string; about: string }> = {
  price: {
    title: 'Electricity prices',
    about: 'The import price the plan counted on, against the price that applied in the end. A day ahead the '
      + 'prices are not published yet: the plan works with an estimate. Where the learned price forecast made '
      + 'it, the shading is the range it expected 8 of 10 prices in, and an hour outside it is marked.',
  },
  solar: {
    title: 'Solar',
    about: 'The solar production the plan counted on, against what the PV systems produced.',
  },
  load: {
    title: 'Consumption',
    about: 'Everything Nornwatt does not control, added together: the household, the consumers with a learned '
      + 'or a fixed forecast and the loads billed separately, against what they consumed. Batteries, cars and '
      + 'the devices Nornwatt schedules itself are left out.',
  },
}
const text = computed(() => TEXT[props.metric])
const colors = () => {
  const c = series()
  const r = colours()
  return { price: c.import, solar: r.group('solar'), load: r.group('home') }
}
const byDay = computed(() => props.metric !== 'price')
const traces = computed(() => byDay.value
  ? dailyTraces(props.data, props.metric, props.lead, colors())
  : accuracyTraces(props.data, props.metric, props.lead, colors()))
const hasForecast = computed(() => props.lead != null
  && (props.data?.[props.metric]?.forecast?.[String(props.lead)] ?? []).some(v => v != null))
const figure = computed(() => deviationText(props.data, props.metric, props.lead))
const inRange = computed(() => (props.metric === 'price' ? rangeText(props.data, props.lead) : ''))
const LAYOUT = computed(() => ({
  yaxis: { title: unitOf(props.metric), rangemode: props.metric === 'price' ? 'normal' : 'tozero' },
  xaxis: byDay.value
    // A tick a day, a week apart over a month.
    ? { type: 'date', dtick: 86_400_000 * ((props.data?.days ?? 7) > 14 ? 7 : 1), tickformat: '%a<br>%d.%m.' }
    // As the savings timeline: the hour with its day while ticks are closer than a day.
    : {
        type: 'date',
        tickformatstops: [
          { dtickrange: [null, 86_400_000], value: '%H:%M<br>%a %d.%m.' },
          { dtickrange: [86_400_000, null], value: '%a<br>%d.%m.' },
        ],
      },
  barmode: 'group',
}))
</script>

<template>
  <div class="panel full" :data-testid="'accuracy-' + metric">
    <div class="panel-head">
      <h2>{{ text.title }} <InfoHint>{{ text.about }}</InfoHint></h2>
      <span class="accuracy-figure" data-testid="accuracy-figure">{{ figure }}</span>
    </div>
    <p v-if="inRange" class="panel-hint accuracy-range" data-testid="accuracy-in-range">{{ inRange }}</p>
    <PlotlyChart v-if="traces.length" :traces="traces" :layout="LAYOUT" height="240px" data-testid="accuracy-chart" />
    <p v-if="data && !hasForecast" class="panel-hint" style="margin:6px 0 0">
      No forecast recorded for these days yet: the forecast the plan uses is kept from the first night on.
    </p>
  </div>
</template>

<style scoped>
.accuracy-range { margin:-4px 0 4px; }
</style>
