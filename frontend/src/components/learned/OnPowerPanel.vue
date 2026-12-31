<script setup lang="ts">
// A switched load's power while on, learned from its plug's power sensor.
import { computed } from 'vue'
import PlotlyChart from '../PlotlyChart'
import InfoHint from '../InfoHint.vue'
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
      <div class="k">{{ $t('learning.onPower.panel.learned') }}<InfoHint>
        <span data-testid="on-power-note"><i18n-t keypath="learning.onPower.panel.note" scope="global">
          <template #switch><code>{{ item.entities?.switch }}</code></template>
          <template #sensor><code>{{ (item.entities?.power ?? []).join(' − ') }}</code></template>
          <template #settle>{{ item.settle_min }}</template>
          <template #hours>{{ item.min_on_hours }}</template>
          <template #runs>{{ item.min_runs }}</template>
        </i18n-t></span>
      </InfoHint></div>
      <div class="v" data-testid="on-power-learned">{{ onPower.learned }}</div>
      <div class="savings-sub">{{ onPower.basis }}</div>
    </div>
    <div class="card">
      <div class="k">{{ $t('learning.onPower.panel.configured') }}</div>
      <div class="v">{{ onPower.configured }}</div>
      <div class="savings-sub">{{ $t('learning.onPower.panel.configuredSub') }}</div>
    </div>
    <div class="card">
      <div class="k">{{ $t('learning.onPower.panel.used') }}</div>
      <div class="v" data-testid="on-power-used">{{ onPower.used }}</div>
      <div class="savings-sub">{{ onPower.usedSub }}</div>
    </div>
  </div>

  <div class="subpanel" v-if="hasRuns">
    <h3>{{ $t('learning.onPower.panel.chartTitle') }}</h3>
    <PlotlyChart :traces="traces" :layout="ON_POWER_LAYOUT" height="240px" />
  </div>

</template>
