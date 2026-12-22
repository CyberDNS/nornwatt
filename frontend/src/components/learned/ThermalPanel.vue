<script setup lang="ts">
// A device kept between two thresholds (aquarium, fridge, AC): how fast its
// value drifts while idle and moves while running.
import { computed } from 'vue'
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
  (v == null ? '—' : `${fmtSigned(toShownDiff(props.item.unit, v), 3)} ${tUnit.value}/h`)
const thermalModes = computed(() => Object.keys(props.item.rates?.running_per_h ?? {}))
const MODE_NAMES: Record<string, string> = { cool: 'Cooling', heat: 'Heating' }
const modeName = (m: string) => MODE_NAMES[m] ?? m
// Start-up loss: the running time (and energy) each start loses.
const startLoss = computed(() => props.item.start_loss ?? null)
const startLossModes = computed(() => Object.entries(startLoss.value?.modes ?? {}))
const thermalForm = computed(() => {
  const m = model.value
  if (!m) return '—'
  if (m.form === 'ambient') {
    return `Pulled towards ambient at ${fmt(m.a * 100, 1)} %/h of the gap`
      + (m.ambient_mean != null ? ` (rates at ${val(m.ambient_mean, 1)} ${tUnit.value} ambient)` : '')
  }
  if (m.form === 'equilibrium' && m.equilibrium != null) {
    return `Drifts towards ${val(m.equilibrium, 1)} ${tUnit.value} at ${fmt(m.a * 100, 1)} %/h of the gap`
      + ' (learned from the device\'s own history, no ambient input)'
  }
  return 'Constant rates (no ambient input)'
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
const traces = computed(() => thermalTraces(props.item.series ?? [], props.item.unit ?? '', fitColours()))
const layout = computed(() => thermalLayout(props.item, fitColours()))
</script>

<template>
  <div class="subpanel">
    <h3>Measured and model</h3>
    <PlotlyChart v-if="traces.length" :traces="traces" :layout="layout" height="340px" />
    <p v-else class="panel-hint">No measurements to compare the model with yet.</p>
    <div class="footnote">
      Shaded: share of each 15 minutes the device ran. Dashed lines: thresholds
      {{ fmtUpTo(toShownIn(item.unit, item.bottom_threshold), 2) }}–{{ fmtUpTo(toShownIn(item.unit, item.top_threshold), 2) }} {{ tUnit }}.
    </div>
  </div>

  <div class="kpis">
    <div class="card">
      <div class="k">Idle (drift){{ relax ? ` at ${val(item.rates.reference_value, 2)} ${tUnit}` : '' }}</div>
      <div class="v">{{ rate(item.rates.drift_per_h) }}</div>
      <div class="savings-sub">configured {{ rate(item.configured.drift_per_h) }}</div>
    </div>
    <template v-if="relax">
      <div class="card" data-testid="thermal-equilibrium">
        <div class="k">Drifts towards</div>
        <div class="v">{{ val(relax.equilibrium, 1) }} {{ tUnit }}</div>
        <div class="savings-sub">
          <template v-for="(p, i) in relax.at.filter((_, k) => k !== 1)" :key="p.value">{{ i ? ' · ' : '' }}{{ rate(p.drift_per_h) }} at {{ val(p.value, 2) }} {{ tUnit }}</template></div>
      </div>
      <div class="card" data-testid="thermal-relax-rate">
        <div class="k">Relaxation rate</div>
        <div class="v">{{ fmt(relax.rate * 100, 1) }} %/h</div>
        <div class="savings-sub">of the gap to {{ val(relax.equilibrium, 1) }} {{ tUnit }}<template
          v-if="relax.hours != null"> · time constant {{ fmt(relax.hours, 0) }} h</template></div>
      </div>
    </template>
    <div class="card" v-for="m in thermalModes" :key="m">
      <div class="k">{{ modeName(m) }} (net)</div>
      <div class="v">{{ rate(item.rates.running_per_h[m]) }}</div>
      <div class="savings-sub" v-if="item.configured.running_per_h[m] != null">
        configured {{ rate(item.configured.running_per_h[m]) }}</div>
    </div>
    <template v-if="startLoss">
      <div class="card" v-for="[m, l] in startLossModes" :key="'loss-' + m" data-testid="thermal-start-loss">
        <div class="k">Start-up loss{{ startLossModes.length > 1 ? ' · ' + modeName(m) : '' }}</div>
        <div class="v">{{ fmt(l.minutes, 1) }} min of running</div>
        <div class="savings-sub">
          {{ fmt(l.kwh * 1000, 0) }} Wh per start · from {{ l.starts }} starts</div>
      </div>
      <div class="card" v-if="!startLoss.learned" data-testid="thermal-start-loss">
        <div class="k">Start-up loss</div>
        <div class="v">Not learned yet</div>
        <div class="savings-sub" v-if="startLoss.reason">{{ startLoss.reason }}</div>
      </div>
    </template>
    <div class="card">
      <div class="k">Typical error</div>
      <template v-if="model.horizon_error != null">
        <div class="v" data-testid="thermal-error">± {{ diff(model.horizon_error, 2) }} {{ tUnit }}</div>
        <div class="savings-sub">predicting {{ fmt(model.horizon_h, 0) }} h ahead</div>
      </template>
      <template v-else>
        <div class="v">{{ model.rmse == null ? '—' : diff(model.rmse, 3) + ' ' + tUnit + '/h' }}</div>
        <div class="savings-sub">of the rate in one 15-min step (mostly the sensor's resolution)</div>
      </template>
    </div>
  </div>

  <details class="learn-details">
    <summary>How the model works</summary>
    <div class="kpis">
      <div class="card learn-wide">
        <div class="k">Form</div>
        <div class="v learn-formula">{{ thermalForm }}</div>
      </div>
      <div class="card">
        <div class="k">Windows used</div>
        <div class="v">{{ model.windows || '—' }}</div>
        <div class="savings-sub" v-if="model.windows">
          {{ model.off_windows }} idle · {{ Object.values(model.on_windows ?? {}).reduce((a, b) => a + b, 0) }} running · {{ model.outliers }} outliers</div>
      </div>
    </div>
    <div class="footnote">
      The model line in the chart runs on its own from the measured value, restarted every 6 hours, so it
      shows how far the learned rates drift from reality.
      Learned from <code>{{ item.entities.value }}</code>
      and <code>{{ Object.values(item.entities.modes).join(', ') }}</code>
      <template v-if="item.entities.ambient"> with ambient <code>{{ item.entities.ambient }}</code></template>.
      The planner uses these rates; until a model is learned it uses the configured ones.
      <template v-if="relax">
        While off, the value drifts the faster the farther it is from {{ val(relax.equilibrium, 1) }} {{ tUnit }},
        so holding it at the edge of its band takes more running than in the middle. The planner counts
        that, so it pre-cools or pre-heats only as far as the price difference pays for, and the savings'
        thermostat drifts the same way.
      </template>
      <template v-if="startLoss?.learned">
        Start-up loss: after a start the device needs a while before it acts
        <template v-for="[m, l] in startLossModes" :key="'dead-' + m">
          ({{ startLossModes.length > 1 ? modeName(m).toLowerCase() + ': ' : '' }}{{ fmt(l.dead_time_min, 0) }} min),
          and it acts on for {{ fmt(l.coast_min, 0) }} min after a stop;
        </template>
        the difference is the running time each start loses. The planner counts it on every start, so it only
        makes a short run when the price difference pays for it, and the savings' thermostat pays it too.
        A switch-on under a minute is no start.
      </template>
    </div>
  </details>
</template>
