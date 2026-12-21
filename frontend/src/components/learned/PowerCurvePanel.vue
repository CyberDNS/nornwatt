<script setup lang="ts">
// Power by SoC: the learned limits per 5 % SoC bin against the configured
// limit (a car's own; lib/powerCurve), with the minutes behind it.
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import PlotlyChart from '../PlotlyChart'
import { fitColours } from '../../lib/learned/colours'
import {
  curveHeadline, curveSubline, curveTraces as powerCurveTraces, curveWhere, type PowerCurveDirection,
} from '../../lib/powerCurve'
import type { LearnedPowerCurve } from '../../lib/learned/types'

const props = defineProps<{ item: LearnedPowerCurve }>()

const curveDirections = computed(() => props.item.directions ?? [])
const curveName = (d: PowerCurveDirection) => (d.direction === 'charge' ? 'Charging' : 'Discharging')
const curveTraces = (d: PowerCurveDirection) => powerCurveTraces(d, props.item.device_kind, fitColours())
const CURVE_LAYOUT = {
  xaxis: { title: 'SoC %', range: [0, 100] },
  yaxis: { title: 'kW', rangemode: 'tozero' },
  yaxis2: { overlaying: 'y', side: 'right', showgrid: false, title: 'minutes', rangemode: 'tozero' },
  legend: { orientation: 'h', y: -0.25 },
  bargap: 0.1,
}
const curveValue = (d: PowerCurveDirection) => curveHeadline(d, props.item.device_kind)
const curveSub = (d: PowerCurveDirection) => curveSubline(d, props.item.device_kind)
</script>

<template>
  <div class="kpis">
    <div class="card" v-for="d in curveDirections" :key="d.direction">
      <div class="k">{{ curveName(d) }}</div>
      <div class="v">{{ curveValue(d) }}</div>
      <div class="savings-sub" :data-testid="'power-curve-sub-' + d.direction">{{ curveSub(d) }}</div>
    </div>
  </div>

  <div class="subpanel" v-for="d in curveDirections" :key="'chart-' + d.direction"
    :data-testid="'power-curve-' + d.direction">
    <h3>{{ curveName(d) }} power by SoC</h3>
    <PlotlyChart :traces="curveTraces(d)" :layout="CURVE_LAYOUT" height="280px" />
    <div class="footnote" :data-testid="'power-curve-note-' + d.direction">
      <b>{{ curveWhere(d) }}</b>
      <template v-if="item.device_kind === 'vehicle'">
        The car's own power: learned from the minutes it took less than its full request (the most the
        charger is sent), the median of them per 5 % of SoC, once a step has
        {{ item.min_limited_minutes }} minutes. Minutes at a charger with a lower limit do not count.
        Near full, a lower power carries on to the steps above it. At a charger, the plan and the
        control use the lower of the charger's limit and this curve.
      </template>
      <template v-else>
        Learned from the minutes the battery gave clearly less than Nornwatt asked for: the median of them
        per 5 % of SoC, once a step has {{ item.min_limited_minutes }} minutes. Near full, a lower charging
        power carries on to the steps above it; near empty, a lower discharging power to the steps below.
      </template>
    </div>
  </div>

  <p class="section-note" data-testid="power-curve-plan-note">
    <template v-if="item.in_use">
      <b>In the plan:</b>
      <template v-if="item.device_kind === 'vehicle'">a top-off before a deadline takes as long as this
        curve says, and each slot charges at most what the car takes at the SoC it has by then. The charge
        curve's efficiency only applies below its first point.</template>
      <template v-else>the plan and the savings' uncontrolled house charge and discharge at most this
        power at each SoC.</template>
    </template>
    <template v-else>
      <b>Not used by the plan.</b> Set <i>{{ item.device_kind === 'vehicle' ? 'Charge power' : 'Power' }} used
      for planning</i> to <i>Learned power curve</i> in the
      <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: item.device_id } }">{{ item.device_kind === 'vehicle' ? "car's" : "battery's" }} settings ›</RouterLink>
      <template v-if="item.status === 'no_model' || item.status === 'collecting'"> once it has learned {{ item.device_kind === 'vehicle' ? 'what the car takes' : 'how it slows down' }}.</template>
    </template>
  </p>
</template>
