<script setup lang="ts">
// A switched load's power while on, learned from its plug's power sensor.
import { computed } from 'vue'
import PlotlyChart from '../PlotlyChart'
import { onPowerText } from '../../lib/learned'
import { fitColours } from '../../lib/learned/colours'
import { measuredRuns, ON_POWER_LAYOUT, onPowerTraces } from '../../lib/learned/onPowerChart'
import type { LearnedOnPower } from '../../lib/learned/types'

const props = defineProps<{ item: LearnedOnPower }>()

const onPower = computed(() => onPowerText(props.item))
const hasRuns = computed(() => measuredRuns(props.item.recent_runs).length > 0)
const traces = computed(() => onPowerTraces(props.item, fitColours()))
</script>

<template>
  <div class="kpis" data-testid="on-power">
    <div class="card">
      <div class="k">Learned power while on</div>
      <div class="v" data-testid="on-power-learned">{{ onPower.learned }}</div>
      <div class="savings-sub">{{ onPower.basis }}</div>
    </div>
    <div class="card">
      <div class="k">Configured</div>
      <div class="v">{{ onPower.configured }}</div>
      <div class="savings-sub">a starting value until enough on-time is measured</div>
    </div>
    <div class="card">
      <div class="k">Used by the plan</div>
      <div class="v" data-testid="on-power-used">{{ onPower.used }}</div>
      <div class="savings-sub">{{ onPower.usedSub }}</div>
    </div>
  </div>

  <div class="subpanel" v-if="hasRuns">
    <h3>Power while running, per run</h3>
    <PlotlyChart :traces="traces" :layout="ON_POWER_LAYOUT" height="240px" />
  </div>

  <p class="section-note" data-testid="on-power-note">
    Learned from the history Home Assistant keeps of <code>{{ item.entities?.switch }}</code> and its power
    sensor <code>{{ (item.entities?.power ?? []).join(' − ') }}</code>: the typical draw while the switch is
    on, leaving out the first {{ item.settle_min }} minutes after each switch-on, the last minute before each
    switch-off, gaps and the minutes in which the load idles. It replaces the configured value once
    {{ item.min_on_hours }} hours in {{ item.min_runs }} runs are measured, in the plan, the savings, the
    control and the self-test. The live power always comes from the sensor.
  </p>
</template>
