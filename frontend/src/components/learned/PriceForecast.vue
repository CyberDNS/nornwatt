<script setup lang="ts">
import type { LearnedPrice } from '../../api'
import { computed, onMounted, ref } from 'vue'
import { fetchLearned, readableError, refitLearned } from '../../api'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { series, withAlpha } from '../../lib/chartTheme'
import { learnedDeviceId } from '../../lib/deviceLinks'
import { dayStart, fmt, fmtDateTime } from '../../lib/format'
import { learnedStatus, pricePlanUse } from '../../lib/learned'
import { priceHover, priceScale, priceValueMwh } from '../../lib/money'
import { hoverX, plotFormat, plotTime } from '../../lib/plotTime'
import PlotlyChart from '../PlotlyChart'

// The learned spot price forecast (an entry of /api/learned with kind
// "price"): the estimates for the days after the published prices with the
// range most errors stayed in, and how far off it was, per day ahead, on the
// days whose prices are published by now.  The API gives prices per MWh;
// shown per kWh in the unit of every other price (ct/kWh).
const props = defineProps<{ id: string }>()
const item = ref<LearnedPrice | null>(null)
const error = ref('')
const busy = ref(false)

async function load() {
  try {
    // /api/learned files a forecast under its id without "_forecast".
    const rows = await fetchLearned({ deviceId: learnedDeviceId({ id: props.id }) })
    item.value = rows.find((r): r is LearnedPrice => r.kind === 'price' && r.id === props.id) ?? null
    error.value = ''
  } catch (e) {
    error.value = readableError(e)
  }
}
onMounted(load)

async function refit() {
  if (busy.value) return
  busy.value = true
  try {
    await refitLearned(props.id)
    await load()
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = false
  }
}

const ct = (perMwh: number | null | undefined) => priceValueMwh(perMwh)
const scale = computed(() => priceScale())
const status = computed(() => learnedStatus(item.value))
// Whether the last plan used the estimates drawn here.
const planUse = computed(() => pricePlanUse(item.value))
// Not used: the curve is dimmed and named so, without its range.
const dimmed = computed(() => planUse.value.used === false)
const fittedAt = computed(() => (item.value?.model?.fitted_at ? fmtDateTime(item.value.model.fitted_at) : '—'))
const hover = () => `${hoverX('dayTime')}  ${priceHover()}<extra>%{fullData.name}</extra>`

const forecastTraces = computed(() => {
  const f = item.value?.forecast
  if (!f) return []
  const c = series()
  const HOVER = hover()
  const est = f.estimates ?? []
  const x = est.map(e => plotTime(e.t))
  const banded = est.some(e => e.low != null)
  return [
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
    { name: 'Published', mode: 'lines', x: (f.published ?? []).map(p => plotTime(p.t)),
      y: (f.published ?? []).map(p => ct(p.price)), line: { color: c.import, shape: 'hv' }, hovertemplate: HOVER },
=======
    { name: t('learning.price.chart.published'), mode: 'lines', x: (f.published ?? []).map(p => plotTime(p.t)),
      y: (f.published ?? []).map(p => ct(p.price)), line: { color: c.import, shape: 'hv' }, hovertemplate: hover() },
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
    ...(banded && !dimmed.value
      ? [
          { name: 'low', mode: 'lines', x, y: est.map(e => ct(e.low)), line: { width: 0, shape: 'hv' },
            hoverinfo: 'skip', showlegend: false },
          { name: t('learning.price.chart.range'), mode: 'lines', x, y: est.map(e => ct(e.high)),
            line: { width: 0, shape: 'hv' }, fill: 'tonexty', fillcolor: withAlpha(c.import, 0.18), hoverinfo: 'skip' },
        ]
      : []),
    { name: dimmed.value ? t('learning.price.chart.estimatedNotUsed') : t('learning.price.chart.estimated'), mode: 'lines', x, y: est.map(e => ct(e.price)),
      opacity: dimmed.value ? 0.35 : 1,
      line: { color: c.import, dash: 'dot', shape: 'hv' }, hovertemplate: HOVER },
  ]
})

// Per day ahead: measured on the days published since, and on the days it learned from.
const rows = computed(() => {
  const measured = new Map((item.value?.accuracy ?? []).map(a => [a.lead, a]))
  const trained = new Map((item.value?.model?.leads ?? []).map(l => [l.lead, l]))
  const leads = [...new Set([...measured.keys(), ...trained.keys()])].sort((a, b) => a - b)
  return leads.map((lead) => {
    const m = measured.get(lead)
    return {
      lead,
      days: m?.days ?? 0,
      mae: ct(m?.mae),
      pct: m ? (100 * m.mae) / Math.max(m.mean_price, 1) : null,
      repeat: ct(m?.repeat_mae),
      trained: ct(trained.get(lead)?.mae),
    }
  })
})
const leadName = (lead: number) => {
  if (lead === 1) return t('learning.price.lead.first')
  if (lead === 2) return t('learning.price.lead.second')
  return lead === 3 ? t('learning.price.lead.third') : t('learning.price.lead.nth', { n: lead })
}

// The last days: the real prices and what was estimated one and two days ahead.
const recentTraces = computed(() => {
  const recent = item.value?.recent ?? []
  if (!recent.length) return []
  const c = series()
  const HOVER = hover()
  const x: string[] = []
  const real: (number | null)[] = []
  const lead1: (number | null)[] = []
  const lead2: (number | null)[] = []
  for (const day of recent) {
    const start = dayStart(day.date).getTime()
    day.real.forEach((v, i) => {
      x.push(plotTime(new Date(start + i * 900_000).toISOString()))
      real.push(ct(v))
      lead1.push(ct(day.leads?.['1']?.[i]))
      lead2.push(ct(day.leads?.['2']?.[i]))
    })
  }
  return [
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
    { name: 'Published', mode: 'lines', x, y: real, line: { color: c.import, shape: 'hv' }, hovertemplate: HOVER },
    { name: 'Estimated 1 day ahead', mode: 'lines', x, y: lead1, connectgaps: false,
      line: { color: c.export, dash: 'dot', shape: 'hv' }, hovertemplate: HOVER },
    { name: 'Estimated 2 days ahead', mode: 'lines', x, y: lead2, connectgaps: false,
      line: { color: c.solar, dash: 'dot', shape: 'hv' }, hovertemplate: HOVER },
=======
    { name: t('learning.price.chart.published'), mode: 'lines', x, y: real, line: { color: c.import, shape: 'hv' }, hovertemplate: hover() },
    { name: t('learning.price.chart.estimated1'), mode: 'lines', x, y: lead1, connectgaps: false,
      line: { color: c.export, dash: 'dot', shape: 'hv' }, hovertemplate: hover() },
    { name: t('learning.price.chart.estimated2'), mode: 'lines', x, y: lead2, connectgaps: false,
      line: { color: c.solar, dash: 'dot', shape: 'hv' }, hovertemplate: hover() },
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
  ]
})
const xaxis = () => ({ type: 'date', tickformat: plotFormat('dayTime') })
// Days ENTSO-E already lists the prices of an earlier auction for.
const usesAuction = computed(() => (item.value?.forecast?.estimates ?? []).some(e => e.source === 'auction'))
/** The note under the chart: what the price is, and where its first days come from. */
const chartNote = computed(() => {
  const parts = [t('learning.price.note.spot')]
  if (usesAuction.value) parts.push(t('learning.price.note.auction'))
  if (item.value?.status === 'learning') parts.push(t('learning.price.note.learning'))
  else if (item.value?.status === 'weekly_mean') parts.push(t('learning.price.note.weeklyMean'))
  return parts.join(' ')
})
</script>

<template>
  <div class="learned" data-testid="price-forecast">
    <div v-if="error" class="ev-error">{{ error }}</div>
    <div v-if="!item && !error" class="text-muted-foreground py-2 text-sm">{{ $t('learning.view.loading') }}</div>
    <template v-if="item">
      <div class="learn-head">
        <span :class="['pill', status.cls]">{{ status.text }}</span>
        <span class="learn-spacer"></span>
        <span class="stamp">{{ $t('learning.head.fitted', { at: fittedAt }) }}</span>
        <button class="btn btn-neutral" :disabled="busy" @click="refit">
          {{ busy ? $t('learning.head.refitting') : $t('learning.head.refit') }}
        </button>
      </div>
      <div v-if="item.last_error" class="footnote">{{ $t('learning.price.lastError', { error: backendText(item.last_error) }) }}</div>
      <div v-if="planUse.used === false" class="plan-notice" data-testid="price-plan-use">
        <strong>{{ planUse.text }}.</strong>
        {{ planUse.reason ? $t('learning.price.notUsedReason', { reason: backendText(planUse.reason) }) : $t('learning.price.notUsed') }}
      </div>

      <div class="row2">
        <div class="subpanel">
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
          <h3>Spot price, published and estimated ({{ item.zone }})</h3>
          <PlotlyChart :traces="forecastTraces" :layout="{ yaxis: { title: scale.perKwh }, xaxis: xaxis() }" height="260px" data-testid="price-forecast-chart" />
=======
          <h3>{{ $t('learning.price.chartTitle', { zone: item.zone }) }}</h3>
          <PlotlyChart :traces="forecastTraces" :layout="{ yaxis: { title: 'ct/kWh' }, xaxis: xaxis() }" height="260px" data-testid="price-forecast-chart" />
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
          <div class="footnote">
            {{ chartNote }}
          </div>
        </div>
        <div class="subpanel">
          <h3>{{ $t('learning.price.accuracyTitle') }}</h3>
          <table data-testid="price-forecast-accuracy">
            <thead>
              <tr>
                <th>{{ $t('learning.price.col.after') }}</th><th>{{ $t('learning.accuracy.chart.measured') }}</th>
                <th>{{ $t('learning.price.col.repeating') }}</th><th>{{ $t('learning.price.col.trained') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in rows" :key="r.lead">
                <td>{{ leadName(r.lead) }}</td>
                <td>
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
                  <template v-if="r.days">± {{ fmt(r.mae, scale.short) }} {{ scale.unit }} ({{ fmt(r.pct, 0) }} %) · {{ r.days }} {{ r.days === 1 ? 'day' : 'days' }}</template>
                  <template v-else>not yet</template>
                </td>
                <td>{{ r.repeat == null ? '—' : `± ${fmt(r.repeat, scale.short)} ${scale.unit}` }}</td>
                <td>{{ r.trained == null ? '—' : `± ${fmt(r.trained, scale.short)} ${scale.unit}` }}</td>
=======
                  <template v-if="r.days">{{ $t('learning.price.measured', { error: fmt(r.mae, 1), pct: fmt(r.pct, 0), n: r.days }, r.days) }}</template>
                  <template v-else>{{ $t('learning.price.notYet') }}</template>
                </td>
                <td>{{ r.repeat == null ? '—' : $t('learning.price.error', { error: fmt(r.repeat, 1) }) }}</td>
                <td>{{ r.trained == null ? '—' : $t('learning.price.error', { error: fmt(r.trained, 1) }) }}</td>
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
              </tr>
            </tbody>
          </table>
          <div class="footnote">
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
            Mean error per quarter hour in {{ scale.perKwh }}. Measured: the first estimate made for a day against the
            prices published for it later, over the last 90 days. Repeating the last day: what the estimate
            without this forecast would have been off by on the same days.
=======
            {{ $t('learning.price.accuracyFootnote') }}
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
          </div>
        </div>
      </div>

      <div v-if="recentTraces.length" class="subpanel">
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
        <h3>The last days: published and what was estimated before</h3>
        <PlotlyChart :traces="recentTraces" :layout="{ yaxis: { title: scale.perKwh }, xaxis: { type: 'date', tickformat: plotFormat('date') } }" height="260px" />
=======
        <h3>{{ $t('learning.price.recentTitle') }}</h3>
        <PlotlyChart :traces="recentTraces" :layout="{ yaxis: { title: 'ct/kWh' }, xaxis: { type: 'date', tickformat: plotFormat('date') } }" height="260px" />
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
      </div>
    </template>
  </div>
</template>

<style scoped>
.plan-notice {
  margin: 0.5rem 0; padding: 0.6rem 0.8rem; font-size: 0.875rem; border-radius: 0.5rem;
  border: 1px solid color-mix(in srgb, #d97706 45%, transparent);
  background: color-mix(in srgb, #d97706 12%, transparent);
}
</style>
