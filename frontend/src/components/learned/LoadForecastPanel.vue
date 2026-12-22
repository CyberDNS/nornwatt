<script setup lang="ts">
// A consumption forecast: what it expects for the next days, and the model
// (daily energy from the temperature and the kind of day, times an hourly
// shape) with how well it fitted.
import { computed } from 'vue'
import PlotlyChart from '../PlotlyChart'
import DailyChartPanel from './DailyChartPanel.vue'
import DayClassesPanel from './DayClassesPanel.vue'
import LoadCyclePanel from './LoadCyclePanel.vue'
import { cycleTimesText } from '../../lib/cycle'
import { fmt, fmtDayDate, fmtDayDateYear, fmtTemp, fmtTime, fromShown, temperatureUnit } from '../../lib/format'
import { localDay } from '../../lib/plotTime'
import { fitColours } from '../../lib/learned/colours'
import {
  forecastLayout as buildForecastLayout, forecastTraces as buildForecastTraces, SCATTER_LAYOUT,
  scatterTraces as buildScatterTraces, SHAPE_LAYOUT, shapeTraces as buildShapeTraces,
} from '../../lib/learned/loadChart'
import type { ForecastDay, LearnedConsumption } from '../../lib/learned/types'

const props = defineProps<{
  item: LearnedConsumption
  /** The forecast for the next days (the future). */
  showForecast: boolean
  /** The model and how well it fitted (the past). */
  showLearned: boolean
}>()

const model = computed(() => props.item.model ?? null)
const isTemp = computed(() => model.value?.mode === 'temperature')
const days = computed(() => props.item.days ?? [])

const counts = computed(() => {
  const c: Record<string, number> = { used: 0, outlier: 0, excluded: 0, no_temp: 0 }
  for (const d of days.value) c[d.status] = (c[d.status] ?? 0) + 1
  return c
})

const formula = computed(() => {
  const m = model.value
  if (!m) return '—'
  if (m.mode === 'temperature') {
    const side = m.direction === 'cooling' ? 'above' : 'below'
    return `${fmt(m.floor_kwh, 1)} kWh/day + ${fmt(fromShown('temperatureDelta', m.slope_kwh_per_k), 2)} kWh per ${temperatureUnit()} ${side} ${fmtTemp(m.base_temp, 1)}`
  }
  const l = m.level_kwh ?? {}
  if (l.weekday != null && l.weekend != null) {
    return `${fmt(l.weekday, 1)} kWh on weekdays, ${fmt(l.weekend, 1)} kWh on weekends`
  }
  return `${fmt(l.all, 1)} kWh/day`
})

const scatterTraces = computed(() => buildScatterTraces(model.value, days.value, fitColours()))
const shapeTraces = computed(() => buildShapeTraces(model.value, fitColours()))
const forecastTraces = computed(() => buildForecastTraces(props.item.forecast?.points ?? [], fitColours()))
const forecastDays = computed(() => props.item.forecast?.days ?? [])

// The on/off cycle in use now (short-term forecast of a cycling device).
const cycle = computed(() => props.item.cycle ?? null)
const cycleNow = computed(() => (cycle.value?.used ? cycle.value : null))
const forecastLayout = computed(() => buildForecastLayout(cycle.value, fitColours()))

/** What the tag of a forecast day's class says on hover. */
function dayClassTitle(d: ForecastDay): string {
  if (d.household_class === d.day_class) return 'Forecast for this day class'
  const cls = d.household_class ?? ''
  return (props.item.day_types?.labels?.[cls] ?? d.household_class)
    + ': this forecast does not use it, forecast as a regular day'
}

const excludedDays = computed(() =>
  days.value.filter(d => d.status === 'excluded' || d.status === 'outlier').reverse())
</script>

<template>
  <div v-if="showForecast" class="row2">
    <div class="subpanel">
      <h3>Forecast for the next days</h3>
      <PlotlyChart :traces="forecastTraces" :layout="forecastLayout" height="260px" />
      <div v-if="cycleNow" class="footnote" data-testid="cycle-forecast-note">
        {{ cycleNow.on ? 'Running' : 'Paused' }} since {{ fmtTime(cycleNow.since) }} ({{ cycleNow.minutes }} min),
        {{ cycleTimesText(cycleNow) }}. The shaded hours follow the learned run and pause lengths, fading into the daily
        forecast within {{ cycleNow.model?.fade_min }} min.
      </div>
    </div>
    <div class="subpanel">
      <h3>Forecast per day</h3>
      <table>
        <thead><tr><th>Day</th><th v-if="isTemp">Expected temp.</th><th>Energy</th></tr></thead>
        <tbody>
          <tr v-for="d in forecastDays" :key="d.date">
            <td>{{ fmtDayDate(localDay(d.date)) }}
              <span v-if="d.day_class_label" class="day-class-tag" data-testid="forecast-day-class"
                    :title="dayClassTitle(d)">{{ d.day_class_label }}</span>
            </td>
            <td v-if="isTemp">{{ fmtTemp(d.temp, 1) }}</td>
            <td>{{ fmt(d.kwh, 1) }} kWh</td>
          </tr>
        </tbody>
      </table>
      <div class="footnote">The first and last day are only partly inside the planning horizon.</div>
    </div>
  </div>

  <template v-if="showLearned">
  <DailyChartPanel title="Measured and forecast, per day" :days="days" />

  <div class="row2">
    <div class="subpanel">
      <h3>A typical day: share of the day's energy per hour</h3>
      <PlotlyChart :traces="shapeTraces" :layout="SHAPE_LAYOUT()" height="300px" />
    </div>
    <div v-if="model" class="subpanel">
      <h3>How accurate it is</h3>
      <div class="kpis" style="margin-bottom:0">
        <div class="card">
          <div class="k">Typical error</div>
          <div class="v">{{ fmt(model.mae_kwh, 1) }} kWh/day</div>
        </div>
        <div class="card">
          <div class="k">Variance explained</div>
          <div class="v">{{ fmt(model.r2 * 100, 0) }} %</div>
        </div>
        <div class="card">
          <div class="k">Days used</div>
          <div class="v">{{ model.n_days }}</div>
        </div>
      </div>
    </div>
  </div>

  <DayClassesPanel v-if="item.day_types" :view="item.day_types" />

  <LoadCyclePanel v-if="cycle" :cycle="cycle" />

  <details class="learn-details">
    <summary>How the model works</summary>
    <div v-if="model" class="kpis">
      <div class="card learn-wide">
        <div class="k">Daily energy</div>
        <div class="v learn-formula">{{ formula }}</div>
      </div>
      <div class="card">
        <div class="k">Excluded / outliers</div>
        <div class="v">{{ counts.excluded }} / {{ counts.outlier }}</div>
      </div>
      <div class="card">
        <div class="k">Carry-forward</div>
        <div class="v">{{ fmt(model.rho * 100, 0) }} %</div>
      </div>
    </div>
    <div class="subpanel" v-if="isTemp">
      <h3>Daily energy against outdoor temperature</h3>
      <PlotlyChart :traces="scatterTraces" :layout="SCATTER_LAYOUT()" height="340px" />
    </div>
    <div class="footnote">
      The forecast line per day is the fitted curve for each day's measured temperature, without the
      carry-forward correction. Excluded and outlier days are not trained on, nor are days
      without a temperature reading.
      <template v-if="model?.last_day">
        The forecast includes {{ fmt(model.rho * 100, 0) }} % of the {{ fmt(model.last_residual, 1) }} kWh
        model error on {{ model.last_day }}, fading day by day.
      </template>
      Trained on <template v-if="item.own_history">the hourly history Nornwatt keeps of this device (measured, and imported from Home Assistant where set up)</template><code v-else>{{ item.history_entity }}</code>
      <template v-if="item.subtract?.length"> minus
        <template v-for="(e, i) in item.subtract" :key="e"><code>{{ e }}</code><template v-if="i < item.subtract.length - 1">, </template></template>
        (consumers with their own forecast)</template>
      <template v-if="item.temperature_entity"> with <code>{{ item.temperature_entity }}</code></template>
      <template v-if="item.weather_entity">, forecast from <code>{{ item.weather_entity }}</code></template>.
    </div>
    <div class="subpanel" v-if="excludedDays.length">
      <h3>Days not trained on ({{ excludedDays.length }})</h3>
      <div class="learn-scroll">
        <table>
          <thead><tr><th>Day</th><th>Reason</th><th>Measured</th><th>Model</th><th v-if="isTemp">Temp.</th></tr></thead>
          <tbody>
            <tr v-for="d in excludedDays" :key="d.date">
              <td>{{ fmtDayDateYear(localDay(d.date)) }}</td>
              <td>{{ d.status === 'excluded' ? 'Excluded by rule' : 'Outlier' }}</td>
              <td>{{ fmt(d.kwh, 1) }} kWh</td>
              <td>{{ d.model_kwh == null ? '—' : fmt(d.model_kwh, 1) + ' kWh' }}</td>
              <td v-if="isTemp">{{ fmtTemp(d.temp, 1) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </details>
  </template>
</template>
