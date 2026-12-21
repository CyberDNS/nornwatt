<script setup lang="ts">
import { computed } from 'vue'
import { DAYS, formatDays, parseDays } from './weekdays'

// Weekdays of a time-of-use window as seven toggles (Mo … Su).  Writes the
// compact list form (`[mon-fri, sun]`); all seven = unset (every day), shown
// in a lighter tone so it reads as the default.  A value it cannot read stays
// as it is until a day is toggled.
const props = withDefaults(defineProps<{
  modelValue?: unknown
  ariaLabel?: string | null
  /** The days an unset value stands for (default: every day). */
  unset?: number[] | null
}>(), { modelValue: undefined, ariaLabel: null, unset: null })
const emit = defineEmits<{ 'update:modelValue': [value: string[] | undefined] }>()

const selected = computed(() => parseDays(props.modelValue, props.unset))
const labels = DAYS.map(d => d[0].toUpperCase() + d[1])
function toggle(i: number) {
  const next = new Set(selected.value ?? [])
  if (next.has(i)) next.delete(i)
  else next.add(i)
  emit('update:modelValue', formatDays(next, props.unset))
}
const everyDay = computed(() => props.modelValue == null)
const defaultTitle = computed(() => (props.unset ? 'Default' : 'Every day (default)'))
</script>

<template>
  <div :class="['cfg-weekdays', { 'is-every-day': everyDay }]" role="group" :aria-label="ariaLabel ?? undefined"
       :title="everyDay ? defaultTitle : undefined">
    <button v-for="(d, i) in DAYS" :key="d" type="button" class="cfg-weekday"
            :class="{ 'is-on': selected?.has(i) }" :aria-pressed="!!selected?.has(i)" :title="d"
            @click="toggle(i)">{{ labels[i] }}</button>
    <span v-if="selected === null" class="cfg-weekdays-bad">{{ JSON.stringify(modelValue) }} (invalid)</span>
  </div>
</template>
