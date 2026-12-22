<script setup lang="ts">
// Measured against model per day over the training history, with the
// switch of how many days to show.  The slot takes a footnote.
import { computed, ref } from 'vue'
import PlotlyChart from '../PlotlyChart'
import RangeButtons from '../RangeButtons.vue'
import { fitColours } from '../../lib/learned/colours'
import { DAILY_LAYOUT, dailyTraces, DAY_RANGES, type DayRange } from '../../lib/learned/dailyChart'
import type { LearnedDay } from '../../lib/learned/types'

const props = defineProps<{ title: string, days: LearnedDay[] }>()

const range = ref<DayRange>(DAY_RANGES[1])
const traces = computed(() => dailyTraces(props.days, range.value.days, fitColours()))
</script>

<template>
  <div class="subpanel">
    <div class="panel-head">
      <h3>{{ title }}</h3>
      <span class="learn-spacer"></span>
      <RangeButtons :ranges="DAY_RANGES" :active="range" @pick="(r: DayRange) => (range = r)" />
    </div>
    <PlotlyChart :traces="traces" :layout="DAILY_LAYOUT()" height="300px" />
    <slot />
  </div>
</template>
