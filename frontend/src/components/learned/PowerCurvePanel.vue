<script setup lang="ts">
// Power by SoC: the learned limits per 5 % SoC bin against the configured
// limit (a car's own; lib/powerCurve), with the minutes behind it.
import { computed } from 'vue'
import { t } from '../../i18n'
import { RouterLink } from 'vue-router'
import PlotlyChart from '../PlotlyChart'
import { fitColours } from '../../lib/learned/colours'
import {
  curveHeadline, curveSubline, curveTraces as powerCurveTraces, curveWhere, type PowerCurveDirection,
} from '../../lib/powerCurve'
import type { LearnedPowerCurve } from '../../lib/learned/types'

const props = defineProps<{ item: LearnedPowerCurve }>()

const curveDirections = computed(() => props.item.directions ?? [])
const curveName = (d: PowerCurveDirection) => (d.direction === 'charge' ? t('learning.powerCurve.panel.charging') : t('learning.powerCurve.panel.discharging'))
const curveTraces = (d: PowerCurveDirection) => powerCurveTraces(d, props.item.device_kind, fitColours())
const CURVE_LAYOUT = computed(() => ({
  xaxis: { title: t('learning.powerCurve.panel.socAxis'), range: [0, 100] },
  yaxis: { title: 'kW', rangemode: 'tozero' },
  yaxis2: { overlaying: 'y', side: 'right', showgrid: false, title: t('learning.powerCurve.panel.minutesAxis'), rangemode: 'tozero' },
  legend: { orientation: 'h', y: -0.25 },
  bargap: 0.1,
}))
const car = computed(() => props.item.device_kind === 'vehicle')
/** The note under the charts: how the plan uses the curve, or how to make it. */
const planNoteKey = computed(() => {
  if (props.item.in_use) return car.value ? 'learning.powerCurve.planNote.inUseVehicle' : 'learning.powerCurve.planNote.inUseBattery'
  const learning = props.item.status === 'no_model' || props.item.status === 'collecting'
  if (car.value) return learning ? 'learning.powerCurve.planNote.notUsedVehicleLearning' : 'learning.powerCurve.planNote.notUsedVehicle'
  return learning ? 'learning.powerCurve.planNote.notUsedBatteryLearning' : 'learning.powerCurve.planNote.notUsedBattery'
})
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
    <h3>{{ d.direction === 'charge' ? $t('learning.powerCurve.panel.chargeTitle') : $t('learning.powerCurve.panel.dischargeTitle') }}</h3>
    <PlotlyChart :traces="curveTraces(d)" :layout="CURVE_LAYOUT" height="280px" />
    <div class="footnote" :data-testid="'power-curve-note-' + d.direction">
      <i18n-t :keypath="item.device_kind === 'vehicle' ? 'learning.powerCurve.panel.footnoteVehicle' : 'learning.powerCurve.panel.footnoteBattery'" scope="global">
        <template #where><b>{{ curveWhere(d) }}</b></template>
        <template #minutes>{{ item.min_limited_minutes }}</template>
      </i18n-t>
    </div>
  </div>

  <p class="section-note" data-testid="power-curve-plan-note">
    <i18n-t v-if="item.in_use" :keypath="planNoteKey" scope="global">
      <template #inPlan><b>{{ $t('learning.planNote.inPlan') }}</b></template>
    </i18n-t>
    <i18n-t v-else :keypath="planNoteKey" scope="global">
      <template #notUsed><b>{{ $t('learning.planNote.notUsed') }}</b></template>
      <template #setting><i>{{ car ? $t('learning.powerCurve.planNote.settingVehicle') : $t('learning.powerCurve.planNote.settingBattery') }}</i></template>
      <template #value><i>{{ $t('learning.powerCurve.planNote.value') }}</i></template>
      <template #link>
        <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: item.device_id } }">{{ car ? $t('learning.planNote.carSettings') : $t('learning.planNote.batterySettings') }}</RouterLink>
      </template>
    </i18n-t>
  </p>
</template>
