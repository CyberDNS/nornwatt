<script setup lang="ts">
import type { EvWeeklyTarget } from '../../api'
import { ref } from 'vue'
import NumberInput from '../NumberInput.vue'
import { weekdayName } from '../../lib/format'

// A car's weekly charge plan: per weekday whether it has a target, the
// target and the time it is due.  The card saves the rows edited here.
const props = defineProps<{
  /** The stored plan, one row per ISO weekday. */
  weekly: EvWeeklyTarget[]
  busy?: boolean
}>()
defineEmits<{ save: [weekly: EvWeeklyTarget[]] }>()

const rows = ref<EvWeeklyTarget[]>(props.weekly.map(r => ({ ...r })))
const dirty = ref(false)
const edited = (): EvWeeklyTarget[] => rows.value.map(r => ({
  weekday: r.weekday,
  enabled: r.enabled,
  target_soc_pct: Number(r.target_soc_pct),
  target_by: r.target_by,
}))
</script>

<template>
  <div class="ev-weekly">
    <div class="ev-weekly-grid">
      <div v-for="row in rows" :key="row.weekday" class="ev-weekly-row">
        <label class="ev-weekly-day">
          <input type="checkbox" v-model="row.enabled" :disabled="busy" @change="dirty = true" />
          {{ weekdayName(row.weekday % 7, false) }}
        </label>
        <NumberInput v-model="row.target_soc_pct" :decimals="0"
          :disabled="busy || !row.enabled" @input="dirty = true" />
        <span class="ev-weekly-pct">%</span>
        <input type="time" v-model="row.target_by"
          :disabled="busy || !row.enabled" @input="dirty = true" />
      </div>
      <div class="ev-weekly-actions">
        <button class="btn btn-primary" :disabled="busy || !dirty" @click="$emit('save', edited())">{{ $t('cars.weekly.save') }}</button>
      </div>
    </div>
  </div>
</template>
