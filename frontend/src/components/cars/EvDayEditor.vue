<script setup lang="ts">
import type { EvDay } from '../../api'
import { ref } from 'vue'
import NumberInput from '../NumberInput.vue'

// One day of a car's charge plan: another target for that day, skipping it,
// or back to the weekly plan.  The card saves what is chosen here.
const props = defineProps<{
  day: EvDay
  /** The car's charge limit: the target offered for a day without one. */
  limitPct?: number | null
  busy?: boolean
}>()
defineEmits<{
  save: [target: { target_soc_pct: number, target_by: string }]
  skip: []
  revert: []
}>()

const soc = ref(props.day.target_soc_pct ?? props.limitPct ?? 90)
const time = ref(props.day.target_by ?? '06:00')
</script>

<template>
  <div class="ev-day-editor">
    <div class="ev-day-editor-title">
      {{ day.date }}
      <span v-if="day.source === 'override' || day.source === 'skip'" class="pill pill-warn">modified</span>
    </div>
    <div class="ev-inputs">
      <div class="ev-input-group">
        <label>SoC %</label>
        <NumberInput v-model="soc" :decimals="0" :disabled="busy" />
      </div>
      <div class="ev-input-group">
        <label>Time</label>
        <input type="time" v-model="time" :disabled="busy" />
      </div>
    </div>
    <div class="ev-day-editor-actions">
      <button class="btn btn-primary" :disabled="busy" @click="$emit('save', { target_soc_pct: Number(soc), target_by: time })">Save for this day</button>
      <button class="btn btn-neutral" :disabled="busy || day.source === 'skip'" @click="$emit('skip')">Skip day</button>
      <button class="btn btn-neutral" :disabled="busy || (day.source !== 'override' && day.source !== 'skip')"
        @click="$emit('revert')">Revert to weekly</button>
    </div>
  </div>
</template>
