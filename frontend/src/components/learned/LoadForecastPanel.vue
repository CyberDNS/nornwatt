<script setup lang="ts">
import DetailsFold from '../DetailsFold.vue'
import InfoHint from '../InfoHint.vue'
// A consumption forecast: what it expects for the next days, and the model
// (daily energy from the temperature and the kind of day, times an hourly
// shape) with how well it fitted.
import { computed } from 'vue'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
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
    const values = {
      floor: fmt(m.floor_kwh, 1), slope: fmt(fromShown('temperatureDelta', m.slope_kwh_per_k), 2),
      unit: temperatureUnit(), base: fmtTemp(m.base_temp, 1),
    }
    return m.direction === 'cooling' ? t('learning.load.formula.cooling', values) : t('learning.load.formula.heating', values)
  }
  const l = m.level_kwh ?? {}
  if (l.weekday != null && l.weekend != null) {
    return t('learning.load.formula.weekdayWeekend', { weekday: fmt(l.weekday, 1), weekend: fmt(l.weekend, 1) })
  }
  return t('learning.kwhPerDay', { value: fmt(l.all, 1) })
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
  if (d.household_class === d.day_class) return t('learning.load.dayClass.used')
  const cls = d.household_class ?? ''
  return t('learning.load.dayClass.notUsed', { name: backendText(props.item.day_types?.labels?.[cls] ?? d.household_class) })
}

/** How the forecast's first hours follow the cycle in use. */
const cycleNote = computed(() => {
  const c = cycleNow.value
  if (!c) return ''
  const values = { since: fmtTime(c.since), minutes: c.minutes, times: cycleTimesText(c) }
  return c.on ? t('learning.load.cycleNote.running', values) : t('learning.load.cycleNote.paused', values)
})
/** What the fit leaves out, and the carry-forward it adds. */
const fitNote = computed(() => {
  const m = model.value
  const base = t('learning.load.footnote.fit')
  if (!m?.last_day) return base
  return `${base} ${t('learning.load.footnote.carry', {
    share: fmt(m.rho * 100, 0), error: fmt(m.last_residual, 1), day: m.last_day,
  })}`
})

const excludedDays = computed(() =>
  days.value.filter(d => d.status === 'excluded' || d.status === 'outlier').reverse())
</script>

<template>
  <div v-if="showForecast" class="row2">
    <div class="subpanel">
      <h3>{{ $t('learning.forecast.title') }}</h3>
      <PlotlyChart :traces="forecastTraces" :layout="forecastLayout" height="260px" />
      <div v-if="cycleNow" class="footnote" data-testid="cycle-forecast-note">
        {{ cycleNote }}<InfoHint>{{ $t('learning.load.cycleNote.shaded', { fade: cycleNow.model?.fade_min ?? '' }) }}</InfoHint>
      </div>
    </div>
    <div class="subpanel">
      <h3>{{ $t('learning.forecast.perDay') }} <InfoHint>{{ $t('learning.forecast.partlyInside') }}</InfoHint></h3>
      <table>
        <thead>
          <tr>
            <th>{{ $t('learning.forecast.day') }}</th><th v-if="isTemp">{{ $t('learning.load.expectedTemp') }}</th>
            <th>{{ $t('learning.forecast.energy') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="d in forecastDays" :key="d.date">
            <td>{{ fmtDayDate(localDay(d.date)) }}
              <span v-if="d.day_class_label" class="day-class-tag" data-testid="forecast-day-class"
                    :title="dayClassTitle(d)">{{ backendText(d.day_class_label) }}</span>
            </td>
            <td v-if="isTemp">{{ fmtTemp(d.temp, 1) }}</td>
            <td>{{ fmt(d.kwh, 1) }} kWh</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <template v-if="showLearned">
  <DailyChartPanel :title="$t('learning.load.dailyTitle')" :days="days">{{ fitNote }}</DailyChartPanel>

  <div class="row2">
    <div class="subpanel">
      <h3>{{ $t('learning.load.shapeTitle') }}</h3>
      <PlotlyChart :traces="shapeTraces" :layout="SHAPE_LAYOUT()" height="300px" />
    </div>
    <div v-if="model" class="subpanel">
      <h3>{{ $t('learning.load.accuracyTitle') }}</h3>
      <div class="kpis" style="margin-bottom:0">
        <div class="card">
          <div class="k">{{ $t('learning.typicalError') }}</div>
          <div class="v">{{ $t('learning.kwhPerDay', { value: fmt(model.mae_kwh, 1) }) }}</div>
        </div>
        <div class="card">
          <div class="k">{{ $t('learning.load.variance') }}</div>
          <div class="v">{{ fmt(model.r2 * 100, 0) }} %</div>
        </div>
        <div class="card">
          <div class="k">{{ $t('learning.daysUsed') }}</div>
          <div class="v">{{ model.n_days }}</div>
        </div>
      </div>
    </div>
  </div>

  <DayClassesPanel v-if="item.day_types" :view="item.day_types" />

  <LoadCyclePanel v-if="cycle" :cycle="cycle" />

  <DetailsFold id="learning.loadForecast">
    <div v-if="model" class="kpis">
      <div class="card learn-wide">
        <div class="k">{{ $t('learning.cycle.dailyEnergy') }}<InfoHint>
      <i18n-t keypath="learning.load.footnote.trainedOn" scope="global">
        <template #source>
          <template v-if="item.own_history">{{ $t('learning.load.footnote.ownHistory') }}</template><code v-else>{{ item.history_entity }}</code>
        </template>
        <template #details>
          <template v-if="item.subtract?.length">{{ ' ' }}<i18n-t keypath="learning.load.footnote.minus" scope="global">
            <template #entities>
              <template v-for="(e, i) in item.subtract" :key="e"><code>{{ e }}</code><template v-if="i < item.subtract.length - 1">, </template></template>
            </template>
          </i18n-t></template>
          <template v-if="item.temperature_entity">{{ ' ' }}<i18n-t keypath="learning.load.footnote.with" scope="global">
            <template #entity><code>{{ item.temperature_entity }}</code></template>
          </i18n-t></template>
          <template v-if="item.weather_entity">{{ ', ' }}<i18n-t keypath="learning.load.footnote.weather" scope="global">
            <template #entity><code>{{ item.weather_entity }}</code></template>
          </i18n-t></template>
        </template>
      </i18n-t>
        </InfoHint></div>
        <div class="v learn-formula">{{ formula }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.load.excludedOutliers') }}</div>
        <div class="v">{{ counts.excluded }} / {{ counts.outlier }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.load.carryForward') }}</div>
        <div class="v">{{ fmt(model.rho * 100, 0) }} %</div>
      </div>
    </div>
    <div class="subpanel" v-if="isTemp">
      <h3>{{ $t('learning.load.scatterTitle') }}</h3>
      <PlotlyChart :traces="scatterTraces" :layout="SCATTER_LAYOUT()" height="340px" />
    </div>
    <div class="subpanel" v-if="excludedDays.length">
      <h3>{{ $t('learning.load.notTrained', { n: excludedDays.length }) }}</h3>
      <div class="learn-scroll">
        <table>
          <thead>
            <tr>
              <th>{{ $t('learning.forecast.day') }}</th><th>{{ $t('learning.load.reason') }}</th>
              <th>{{ $t('learning.thermal.chart.measured') }}</th><th>{{ $t('learning.chart.model') }}</th>
              <th v-if="isTemp">{{ $t('learning.load.temp') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in excludedDays" :key="d.date">
              <td>{{ fmtDayDateYear(localDay(d.date)) }}</td>
              <td>{{ d.status === 'excluded' ? $t('learning.load.excludedByRule') : $t('learning.load.outlier') }}</td>
              <td>{{ fmt(d.kwh, 1) }} kWh</td>
              <td>{{ d.model_kwh == null ? '—' : fmt(d.model_kwh, 1) + ' kWh' }}</td>
              <td v-if="isTemp">{{ fmtTemp(d.temp, 1) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </DetailsFold>
  </template>
</template>
