<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { valueOf } from './dom'
import { MONTH_LENGTH as LENGTH, MONTH_NUMBERS, monthName, parseMonthDay } from './monthDay'

// A day of the year without the year (MM-DD, e.g. a season's first day) as
// a day and a month dropdown.  The value is written once both are chosen.  A
// value it cannot read stays visible, marked invalid.
const props = withDefaults(defineProps<{
  modelValue?: unknown
  ariaLabel?: string | null
}>(), { modelValue: undefined, ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: string | undefined] }>()

const day = ref(''), month = ref('')
const bad = computed(() => props.modelValue != null && props.modelValue !== '' && !parseMonthDay(props.modelValue))
watch(() => props.modelValue, (v) => {
  const p = parseMonthDay(v)
  if (p) { day.value = String(p.day); month.value = String(p.month) }
  else if (v == null || v === '') { day.value = ''; month.value = '' }
}, { immediate: true })
const days = computed(() => Array.from({ length: month.value ? LENGTH[Number(month.value) - 1] : 31 }, (_, i) => String(i + 1)))
function pick(which: 'day' | 'month', v: string) {
  if (which === 'day') day.value = v
  else month.value = v
  if (!day.value && !month.value) return emit('update:modelValue', undefined)
  if (!day.value || !month.value) return
  const d = Math.min(Number(day.value), LENGTH[Number(month.value) - 1])
  day.value = String(d)
  emit('update:modelValue', `${month.value.padStart(2, '0')}-${String(d).padStart(2, '0')}`)
}
</script>

<template>
  <div class="cfg-time" role="group" :aria-label="ariaLabel ?? undefined">
    <select :value="day" :aria-label="ariaLabel ? $t('settings.date.ofField', { field: ariaLabel, part: $t('settings.date.day') }) : $t('settings.date.day')" @change="pick('day', valueOf($event))">
      <option value="">{{ $t('settings.date.day') }}</option>
      <option v-for="d in days" :key="d" :value="d">{{ d }}</option>
    </select>
    <select :value="month" :aria-label="ariaLabel ? $t('settings.date.ofField', { field: ariaLabel, part: $t('settings.date.month') }) : $t('settings.date.month')" @change="pick('month', valueOf($event))">
      <option value="">{{ $t('settings.date.month') }}</option>
      <option v-for="m in MONTH_NUMBERS" :key="m" :value="String(m)">{{ monthName(m) }}</option>
    </select>
    <span v-if="bad" class="cfg-weekdays-bad">{{ $t('settings.field.invalid', { value: String(modelValue) }) }}</span>
  </div>
</template>
