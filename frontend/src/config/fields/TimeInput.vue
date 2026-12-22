<script setup lang="ts">
import { computed } from 'vue'
import { valueOf } from './dom'

// A time on a quarter hour (HH:MM) as an hour and a minute dropdown, so only
// valid times can be picked.  `end` also offers 24:00 (the end of the day).
// A value that is not on a quarter hour stays visible, marked invalid.
const props = withDefaults(defineProps<{
  modelValue?: unknown
  end?: boolean
  ariaLabel?: string | null
}>(), { modelValue: undefined, end: false, ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: string | undefined] }>()

const pad = (n: number) => String(n).padStart(2, '0')
const hours = computed(() => Array.from({ length: props.end ? 25 : 24 }, (_, i) => pad(i)))
const MINUTES = ['00', '15', '30', '45']
const parts = computed(() => {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(props.modelValue ?? '').trim())
  if (!m) return { hour: '', minute: '', bad: props.modelValue != null && props.modelValue !== '' }
  const hour = pad(Number(m[1]))
  const bad = !hours.value.includes(hour) || !MINUTES.includes(m[2]) || (hour === '24' && m[2] !== '00')
  return { hour, minute: m[2], bad }
})
function set(hour: string, minute: string) {
  if (!hour) return emit('update:modelValue', undefined)
  emit('update:modelValue', `${hour}:${hour === '24' || !MINUTES.includes(minute) ? '00' : minute}`)
}
</script>

<template>
  <div class="cfg-time" role="group" :aria-label="ariaLabel ?? undefined">
    <select :value="parts.bad ? '' : parts.hour" :aria-label="ariaLabel ? $t('settings.date.ofField', { field: ariaLabel, part: $t('settings.date.hour') }) : $t('settings.date.hour')"
            @change="set(valueOf($event), parts.minute)">
      <option value="">--</option>
      <option v-for="h in hours" :key="h" :value="h">{{ h }}</option>
    </select>
    <span class="cfg-time-sep">:</span>
    <select :value="parts.bad ? '' : parts.minute" :disabled="!parts.hour || parts.hour === '24'"
            :aria-label="ariaLabel ? $t('settings.date.ofField', { field: ariaLabel, part: $t('settings.date.minute') }) : $t('settings.date.minute')" @change="set(parts.hour, valueOf($event))">
      <option value="" disabled>--</option>
      <option v-for="m in MINUTES" :key="m" :value="m">{{ m }}</option>
    </select>
    <span v-if="parts.bad" class="cfg-weekdays-bad">{{ $t('settings.field.invalid', { value: String(modelValue) }) }}</span>
  </div>
</template>
