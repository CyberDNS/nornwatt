<script setup lang="ts">
import DetailsFold from '../DetailsFold.vue'
import InfoHint from '../InfoHint.vue'
// The PV system learned from its measured production: the forecast for the
// next days, and the model with how well it fitted.
import { computed } from 'vue'
import { t } from '../../i18n'
import PlotlyChart from '../PlotlyChart'
import DailyChartPanel from './DailyChartPanel.vue'
import { fmt, fmtDayDate } from '../../lib/format'
import { localDay } from '../../lib/plotTime'
import { fitColours } from '../../lib/learned/colours'
import { PV_FORECAST_LAYOUT, pvForecastTraces } from '../../lib/learned/pvChart'
import type { LearnedPv } from '../../lib/learned/types'

const props = defineProps<{
  item: LearnedPv
  /** The forecast for the next days (the future). */
  showForecast: boolean
  /** The model and how well it fitted (the past). */
  showLearned: boolean
}>()

const model = computed(() => props.item.model ?? null)
const forecastTraces = computed(() => pvForecastTraces(props.item.forecast?.points ?? [], fitColours()))
const forecastDays = computed(() => props.item.forecast?.days ?? [])
/** The panels' direction in words, from degrees off south (negative: east). */
const azimuthText = (az: number | null | undefined) => {
  if (az == null) return '—'
  if (az === 0) return t('learning.pv.south')
  const degrees = fmt(Math.abs(az), 0)
  return az < 0 ? t('learning.pv.eastOfSouth', { degrees }) : t('learning.pv.westOfSouth', { degrees })
}
/** Sun positions that reach less than this share of the clear-sky power count as shaded. */
const SHADED_BELOW = 0.9
const shadedBins = computed(() => Object.values(model.value?.shading ?? {}).filter(v => v < SHADED_BELOW).length)
</script>

<template>
  <div v-if="showForecast" class="row2">
    <div class="subpanel">
      <h3>{{ $t('learning.forecast.title') }}</h3>
      <PlotlyChart :traces="forecastTraces" :layout="PV_FORECAST_LAYOUT()" height="260px" />
      <div v-if="item.intraday" class="footnote">
        {{ $t('learning.pv.intraday', {
          measured: fmt(item.intraday.measured_kw, 2), model: fmt(item.intraday.model_kw, 2),
          delta: (item.intraday.delta_kw >= 0 ? '+' : '−') + fmt(Math.abs(item.intraday.delta_kw), 2),
        }) }}<InfoHint>{{ $t('learning.pv.intradayHint') }}</InfoHint>
      </div>
    </div>
    <div class="subpanel">
      <h3>{{ $t('learning.forecast.perDay') }} <InfoHint>{{ $t('learning.forecast.partlyInside') }}</InfoHint></h3>
      <table>
        <thead><tr><th>{{ $t('learning.forecast.day') }}</th><th>{{ $t('learning.forecast.energy') }}</th></tr></thead>
        <tbody>
          <tr v-for="d in forecastDays" :key="d.date">
            <td>{{ fmtDayDate(localDay(d.date)) }}</td>
            <td>{{ fmt(d.kwh, 1) }} kWh</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <template v-if="showLearned">
  <DailyChartPanel :title="$t('learning.pv.dailyTitle')" :days="item.days ?? []">
    {{ $t('learning.pv.dailyFootnote') }}
  </DailyChartPanel>

  <div v-if="model" class="subpanel">
    <h3>{{ $t('learning.pv.learnedTitle') }} <InfoHint>
      <i18n-t keypath="learning.pv.howFootnote" scope="global">
        <template #entity><code>{{ item.history_entity }}</code></template>
        <template #hours>{{ fmt(item.refit_interval_h, 0) }}</template>
      </i18n-t>
      <RouterLink to="/settings/online-services" class="info-hint-link" data-testid="online-services-link">{{ $t('learning.pv.onlineServices') }}</RouterLink>
    </InfoHint></h3>
    <div class="kpis" style="margin-bottom:0">
      <div class="card">
        <div class="k">{{ $t('learning.pv.orientation') }}</div>
        <div class="v">{{ azimuthText(model.azimuth) }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.pv.tilt') }}</div>
        <div class="v">{{ fmt(model.tilt, 0) }}°</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.pv.powerAt1000') }}</div>
        <div class="v">{{ fmt(model.k * 1000, 1) }} kW</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.pv.inverterLimit') }}</div>
        <div class="v">{{ fmt(model.cap_kw, 1) }} kW</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.typicalError') }}</div>
        <div class="v">{{ $t('learning.kwhPerDay', { value: fmt(model.mae_kwh, 1) }) }}</div>
        <div class="savings-sub">{{ $t('learning.pv.typicalErrorSub', { mean: fmt(model.mean_kwh, 1) }) }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.daysUsed') }}</div>
        <div class="v">{{ model.n_days }}</div>
      </div>
    </div>
  </div>

  <DetailsFold id="learning.pv">
    <div v-if="model" class="kpis">
      <div class="card">
        <div class="k">{{ $t('learning.pv.shaded') }}</div>
        <div class="v">{{ shadedBins }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.pv.snow') }}</div>
        <div class="v">{{ fmt(model.snow_factor * 100, 0) }} %</div>
        <div class="savings-sub">{{ $t('learning.pv.snowHours', { n: model.n_snow_hours }, model.n_snow_hours) }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.daily.suspect') }}</div>
        <div class="v">{{ $t('learning.days', { n: model.suspect_days.length }, model.suspect_days.length) }}</div>
      </div>
    </div>
  </DetailsFold>
  </template>
</template>
