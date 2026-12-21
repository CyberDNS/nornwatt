<script setup lang="ts">
import { valueOf } from './dom'

// Dropdown over a list of { value, label } with an empty choice (or, with
// `defaultValue`, that option marked "(default)" and shown while nothing is set); a current
// value that is not offered stays visible, marked "unknown".
const props = withDefaults(defineProps<{
  options: { value: string, label: string }[]
  modelValue?: string | null
  none?: string
  /** Shown as "… (default)" while nothing is set. */
  defaultValue?: string | null
  ariaLabel?: string | null
}>(), { modelValue: undefined, none: '— none', defaultValue: null, ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: string | undefined] }>()

function pick(v: string) {
  emit('update:modelValue', v && v !== props.defaultValue ? v : undefined)
}
</script>

<template>
  <select :value="modelValue ?? defaultValue ?? ''" :aria-label="ariaLabel ?? undefined"
          @change="pick(valueOf($event))">
    <option v-if="!defaultValue" value="">{{ none }}</option>
    <option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}{{ o.value === defaultValue ? ' (default)' : '' }}</option>
    <option v-if="modelValue && !options.some(o => o.value === modelValue)" :value="modelValue">{{ modelValue }} (unknown)</option>
  </select>
</template>
