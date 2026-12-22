<script setup lang="ts">
// A device kept between two thresholds (aquarium, fridge, AC): how fast its
// value drifts while idle and moves while running.
import { computed } from 'vue'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import PlotlyChart from '../PlotlyChart'
import { fmt, fmtSigned, fmtUpTo, shownUnit, toShownDiff, toShownIn } from '../../lib/format'
import { fitColours } from '../../lib/learned/colours'
import { thermalLayout, thermalTraces } from '../../lib/learned/thermalChart'
import type { LearnedThermal } from '../../lib/learned/types'

const props = defineProps<{ item: LearnedThermal }>()

const model = computed(() => props.item.model)
// Values come in the device's unit; a temperature is shown in the installation's.
const tUnit = computed(() => shownUnit(props.item.unit))
/** A value of the device, in the unit shown. */
const val = (v: number | null | undefined, decimals: number) => fmt(toShownIn(props.item.unit, v), decimals)
/** A difference or error, in the unit shown. */
const diff = (v: number | null | undefined, decimals: number) =>
  (v == null ? '—' : fmt(toShownDiff(props.item.unit, v), decimals))
/** A signed rate in the device's unit per hour. */
const rate = (v: number | null | undefined) =>
  (v == null ? '—' : t('learning.thermal.perHour', { value: fmtSigned(toShownDiff(props.item.unit, v), 3), unit: tUnit.value }))
const thermalModes = computed(() => Object.keys(props.item.rates?.running_per_h ?? {}))
const modeName = (m: string) => {
  if (m === 'cool') return t('learning.thermal.mode.cool')
  return m === 'heat' ? t('learning.thermal.mode.heat') : m
}
// Start-up loss: the running time (and energy) each start loses.
const startLoss = computed(() => props.item.start_loss ?? null)
const startLossModes = computed(() => Object.entries(startLoss.value?.modes ?? {}))
const thermalForm = computed(() => {
  const m = model.value
  if (!m) return '—'
  if (m.form === 'ambient') {
    const rate = fmt(m.a * 100, 1)
    return m.ambient_mean != null
      ? t('learning.thermal.form.ambientAt', { rate, value: val(m.ambient_mean, 1), unit: tUnit.value })
      : t('learning.thermal.form.ambient', { rate })
  }
  if (m.form === 'equilibrium' && m.equilibrium != null) {
    return t('learning.thermal.form.equilibrium', { value: val(m.equilibrium, 1), unit: tUnit.value, rate: fmt(m.a * 100, 1) })
  }
  return t('learning.thermal.form.constant')
})
// "equilibrium" form: the value the device drifts towards while off, how
// fast (share of the gap per hour, and its time constant), and the drift
// at the thresholds and in the middle of the band.
const relax = computed(() => {
  const r = props.item.rates
  if (r?.equilibrium == null) return null
  const perHour = r.relax_per_h ?? 0
  return {
    equilibrium: r.equilibrium,
    rate: perHour,
    hours: perHour > 0 ? 1 / perHour : null,
    at: r.drift_at ?? [],
  }
})
// The footnote's sentences after the first: how the drift grows towards the
// edges of the band, and what a start costs.
const footnoteMore = computed(() => {
  const parts: string[] = []
  if (relax.value) {
    parts.push(t('learning.thermal.footnote.relax', { value: val(relax.value.equilibrium, 1), unit: tUnit.value }))
  }
  if (startLoss.value?.learned) {
    const named = startLossModes.value.length > 1
    const modes = startLossModes.value.map(([m, l]) => {
      const values = { mode: modeName(m).toLowerCase(), dead: fmt(l.dead_time_min, 0), coast: fmt(l.coast_min, 0) }
      return named ? t('learning.thermal.footnote.startLossModeNamed', values) : t('learning.thermal.footnote.startLossMode', values)
    })
    parts.push(t('learning.thermal.footnote.startLoss', { modes: modes.join(' ') }))
  }
  return parts.join(' ')
})
const traces = computed(() => thermalTraces(props.item.series ?? [], props.item.unit ?? '', fitColours()))
const layout = computed(() => thermalLayout(props.item, fitColours()))
</script>

<template>
  <div class="subpanel">
    <h3>{{ $t('learning.thermal.chartTitle') }}</h3>
    <PlotlyChart v-if="traces.length" :traces="traces" :layout="layout" height="340px" />
    <p v-else class="panel-hint">{{ $t('learning.thermal.noMeasurements') }}</p>
    <div class="footnote">
      {{ $t('learning.thermal.chartFootnote', {
        low: fmtUpTo(toShownIn(item.unit, item.bottom_threshold), 2), high: fmtUpTo(toShownIn(item.unit, item.top_threshold), 2), unit: tUnit,
      }) }}
    </div>
  </div>

  <div class="kpis">
    <div class="card">
      <div class="k">{{ relax ? $t('learning.thermal.idleAt', { value: val(item.rates.reference_value, 2), unit: tUnit }) : $t('learning.thermal.idle') }}</div>
      <div class="v">{{ rate(item.rates.drift_per_h) }}</div>
      <div class="savings-sub">{{ $t('learning.thermal.configured', { rate: rate(item.configured.drift_per_h) }) }}</div>
    </div>
    <template v-if="relax">
      <div class="card" data-testid="thermal-equilibrium">
        <div class="k">{{ $t('learning.thermal.driftsTowards') }}</div>
        <div class="v">{{ val(relax.equilibrium, 1) }} {{ tUnit }}</div>
        <div class="savings-sub">
          <template v-for="(p, i) in relax.at.filter((_, k) => k !== 1)" :key="p.value">{{ i ? ' · ' : '' }}{{ $t('learning.thermal.driftAt', { rate: rate(p.drift_per_h), value: val(p.value, 2), unit: tUnit }) }}</template></div>
      </div>
      <div class="card" data-testid="thermal-relax-rate">
        <div class="k">{{ $t('learning.thermal.relaxRate') }}</div>
        <div class="v">{{ $t('learning.thermal.pctPerHour', { value: fmt(relax.rate * 100, 1) }) }}</div>
        <div class="savings-sub">{{ relax.hours != null
          ? $t('learning.thermal.gapToTime', { value: val(relax.equilibrium, 1), unit: tUnit, hours: fmt(relax.hours, 0) })
          : $t('learning.thermal.gapTo', { value: val(relax.equilibrium, 1), unit: tUnit }) }}</div>
      </div>
    </template>
    <div class="card" v-for="m in thermalModes" :key="m">
      <div class="k">{{ $t('learning.thermal.net', { mode: modeName(m) }) }}</div>
      <div class="v">{{ rate(item.rates.running_per_h[m]) }}</div>
      <div class="savings-sub" v-if="item.configured.running_per_h[m] != null">
        {{ $t('learning.thermal.configured', { rate: rate(item.configured.running_per_h[m]) }) }}</div>
    </div>
    <template v-if="startLoss">
      <div class="card" v-for="[m, l] in startLossModes" :key="'loss-' + m" data-testid="thermal-start-loss">
        <div class="k">{{ startLossModes.length > 1 ? $t('learning.thermal.startLossMode', { mode: modeName(m) }) : $t('learning.thermal.startLoss') }}</div>
        <div class="v">{{ $t('learning.thermal.startLossMinutes', { minutes: fmt(l.minutes, 1) }) }}</div>
        <div class="savings-sub">
          {{ $t('learning.thermal.startLossSub', { wh: fmt(l.kwh * 1000, 0), starts: l.starts }) }}</div>
      </div>
      <div class="card" v-if="!startLoss.learned" data-testid="thermal-start-loss">
        <div class="k">{{ $t('learning.thermal.startLoss') }}</div>
        <div class="v">{{ $t('learning.thermal.notLearned') }}</div>
        <div class="savings-sub" v-if="startLoss.reason">{{ backendText(startLoss.reason) }}</div>
      </div>
    </template>
    <div class="card">
      <div class="k">{{ $t('learning.typicalError') }}</div>
      <template v-if="model.horizon_error != null">
        <div class="v" data-testid="thermal-error">± {{ diff(model.horizon_error, 2) }} {{ tUnit }}</div>
        <div class="savings-sub">{{ $t('learning.thermal.predicting', { hours: fmt(model.horizon_h, 0) }) }}</div>
      </template>
      <template v-else>
        <div class="v">{{ model.rmse == null ? '—' : $t('learning.thermal.perHour', { value: diff(model.rmse, 3), unit: tUnit }) }}</div>
        <div class="savings-sub">{{ $t('learning.thermal.rmseSub') }}</div>
      </template>
    </div>
  </div>

  <details class="learn-details">
    <summary>{{ $t('learning.howItWorks') }}</summary>
    <div class="kpis">
      <div class="card learn-wide">
        <div class="k">{{ $t('learning.thermal.form.title') }}</div>
        <div class="v learn-formula">{{ thermalForm }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.thermal.windowsUsed') }}</div>
        <div class="v">{{ model.windows || '—' }}</div>
        <div class="savings-sub" v-if="model.windows">
          {{ $t('learning.thermal.windowsSub', {
            idle: model.off_windows, running: Object.values(model.on_windows ?? {}).reduce((a, b) => a + b, 0), outliers: model.outliers,
          }) }}</div>
      </div>
    </div>
    <div class="footnote">
      <i18n-t :keypath="item.entities.ambient ? 'learning.thermal.footnote.mainAmbient' : 'learning.thermal.footnote.main'" scope="global">
        <template #value><code>{{ item.entities.value }}</code></template>
        <template #modes><code>{{ Object.values(item.entities.modes).join(', ') }}</code></template>
        <template #ambient><code>{{ item.entities.ambient }}</code></template>
      </i18n-t>
      {{ footnoteMore }}
    </div>
  </details>
</template>
