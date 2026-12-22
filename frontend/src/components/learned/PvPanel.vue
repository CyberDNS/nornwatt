<script setup lang="ts">
// The PV system learned from its measured production: the forecast for the
// next days, and the model with how well it fitted.
import { computed } from 'vue'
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
const azimuthText = (az: number | null | undefined) => (az == null ? '—' : az === 0 ? 'south'
  : `${fmt(Math.abs(az), 0)}° ${az < 0 ? 'east' : 'west'} of south`)
/** Sun positions that reach less than this share of the clear-sky power count as shaded. */
const SHADED_BELOW = 0.9
const shadedBins = computed(() => Object.values(model.value?.shading ?? {}).filter(v => v < SHADED_BELOW).length)
</script>

<template>
  <div v-if="showForecast" class="row2">
    <div class="subpanel">
      <h3>Forecast for the next days</h3>
      <PlotlyChart :traces="forecastTraces" :layout="PV_FORECAST_LAYOUT()" height="260px" />
      <div v-if="item.intraday" class="footnote">
        Last hour: measured {{ fmt(item.intraday.measured_kw, 2) }} kW, model {{ fmt(item.intraday.model_kw, 2) }} kW.
        The coming hours are corrected by {{ item.intraday.delta_kw >= 0 ? '+' : '−' }}{{ fmt(Math.abs(item.intraday.delta_kw), 2) }} kW,
        fading within about three hours.
      </div>
    </div>
    <div class="subpanel">
      <h3>Forecast per day</h3>
      <table>
        <thead><tr><th>Day</th><th>Energy</th></tr></thead>
        <tbody>
          <tr v-for="d in forecastDays" :key="d.date">
            <td>{{ fmtDayDate(localDay(d.date)) }}</td>
            <td>{{ fmt(d.kwh, 1) }} kWh</td>
          </tr>
        </tbody>
      </table>
      <div class="footnote">The first and last day are only partly inside the planning horizon.</div>
    </div>
  </div>

  <template v-if="showLearned">
  <DailyChartPanel title="Measured and model, per day" :days="item.days ?? []">
    <div class="footnote">
      The model line is what the archived weather forecast of each day gave, without the correction by the
      last hour. Most of the difference is the weather forecast itself.
    </div>
  </DailyChartPanel>

  <div v-if="model" class="subpanel">
    <h3>What it learned about the PV system</h3>
    <div class="kpis" style="margin-bottom:0">
      <div class="card">
        <div class="k">Orientation</div>
        <div class="v">{{ azimuthText(model.azimuth) }}</div>
      </div>
      <div class="card">
        <div class="k">Tilt</div>
        <div class="v">{{ fmt(model.tilt, 0) }}°</div>
      </div>
      <div class="card">
        <div class="k">Power at 1000 W/m²</div>
        <div class="v">{{ fmt(model.k * 1000, 1) }} kW</div>
      </div>
      <div class="card">
        <div class="k">Inverter limit</div>
        <div class="v">{{ fmt(model.cap_kw, 1) }} kW</div>
      </div>
      <div class="card">
        <div class="k">Typical error</div>
        <div class="v">{{ fmt(model.mae_kwh, 1) }} kWh/day</div>
        <div class="savings-sub">of {{ fmt(model.mean_kwh, 1) }} kWh/day, last 60 days</div>
      </div>
      <div class="card">
        <div class="k">Days used</div>
        <div class="v">{{ model.n_days }}</div>
      </div>
    </div>
  </div>

  <details class="learn-details">
    <summary>How the model works</summary>
    <div v-if="model" class="kpis">
      <div class="card">
        <div class="k">Shaded sun positions</div>
        <div class="v">{{ shadedBins }}</div>
      </div>
      <div class="card">
        <div class="k">With snow on the ground</div>
        <div class="v">{{ fmt(model.snow_factor * 100, 0) }} %</div>
        <div class="savings-sub">{{ model.n_snow_hours }} hours seen</div>
      </div>
      <div class="card">
        <div class="k">Snow or fog on the panels</div>
        <div class="v">{{ model.suspect_days.length }} days</div>
      </div>
    </div>
    <div class="footnote">
      Hour by hour, the measured production of <code>{{ item.history_entity }}</code> is compared with
      what Open-Meteo's forecast for that hour said (direct and diffuse irradiance). From that the model
      learns the orientation, tilt and power of the panels, the inverter limit, a shading factor per sun
      position (what the best clear hours reach there), how far the weather forecast is off per type of sky,
      and how much the panels deliver while snow lies. Hours with snow and days that were forecast clear but
      stayed dark on cold days (snow or fog on the panels) are left out of the training. The forecast applies
      this to Open-Meteo's current forecast and corrects the next hours by the deviation of the last hour.
      Refitted every {{ fmt(item.refit_interval_h, 0) }} h.
    </div>
  </details>
  </template>
</template>
