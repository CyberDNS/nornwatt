<script setup lang="ts">
// Everything learned about one device (one entry of /api/learned), ordered
// from what is useful every day to how the model works: one panel per kind
// of model.
import { computed } from 'vue'
import EfficiencyPanel from './EfficiencyPanel.vue'
import HabitsPanel from './HabitsPanel.vue'
import LearnedHead from './LearnedHead.vue'
import LoadForecastPanel from './LoadForecastPanel.vue'
import OnPowerPanel from './OnPowerPanel.vue'
import PowerCurvePanel from './PowerCurvePanel.vue'
import PvPanel from './PvPanel.vue'
import ThermalPanel from './ThermalPanel.vue'
import type { LearnedItem } from '../../lib/learned/types'

const props = withDefaults(defineProps<{
  /** One entry of /api/learned. */
  item: LearnedItem
  /** What to show: 'forecast' — what the model expects for the next days
   *  (the future); 'learned' — the model and how well it fitted (the past);
   *  'all' — both. */
  part?: 'forecast' | 'learned' | 'all'
}>(), { part: 'all' })
const emit = defineEmits<{ refresh: [] }>()

const showForecast = computed(() => props.part !== 'learned')
const showLearned = computed(() => props.part !== 'forecast')
</script>

<template>
  <div class="learned" data-testid="learned-model">
    <LearnedHead v-if="showLearned" :item="item" @refresh="emit('refresh')" />

    <!-- Only the forecasts (PV, consumption) have a part about the future. -->
    <template v-if="item.kind === 'efficiency'"><EfficiencyPanel v-if="showLearned" :item="item" /></template>
    <template v-else-if="item.kind === 'thermal'"><ThermalPanel v-if="showLearned" :item="item" /></template>
    <template v-else-if="item.kind === 'habits'"><HabitsPanel v-if="showLearned" :item="item" /></template>
    <template v-else-if="item.kind === 'power_curve'"><PowerCurvePanel v-if="showLearned" :item="item" /></template>
    <template v-else-if="item.kind === 'on_power'"><OnPowerPanel v-if="showLearned" :item="item" /></template>
    <PvPanel v-else-if="item.kind === 'pv'" :item="item" :show-forecast="showForecast" :show-learned="showLearned" />
    <LoadForecastPanel v-else :item="item" :show-forecast="showForecast" :show-learned="showLearned" />
  </div>
</template>
