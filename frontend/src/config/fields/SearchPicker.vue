<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed } from 'vue'
import Combobox, { type ComboItem } from './Combobox.vue'
import { inheritedPlaceholder } from './inherited'

// One of many choices, found by typing (a time zone, a currency, a country).
// Items show the name with the code beside it; the field holds the code.
// With `open_choices` any other value can be typed (the server checks it).
// Emptying the field leaves the key out of the file.
const props = withDefaults(defineProps<{
  spec: ParamSpec
  modelValue?: unknown
  ariaLabel?: string | null
}>(), { modelValue: undefined, ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const items = computed<ComboItem[]>(() => (props.spec.choices ?? []).map((c) => {
  const label = props.spec.choice_labels?.[c]
  return { value: c, label: label ?? c, meta: label && !label.includes(c) ? c : null }
}))
const placeholder = computed(() => inheritedPlaceholder(props.spec))
const chosen = computed(() => {
  const v = props.modelValue
  if (v == null || v === '') return null
  const label = props.spec.choice_labels?.[String(v)]
  return label && label !== v ? label : null
})
</script>

<template>
  <div class="cfg-search">
    <Combobox :model-value="modelValue" :items="items" :placeholder="placeholder" :aria-label="ariaLabel"
              @update:model-value="emit('update:modelValue', $event)" />
    <span v-if="chosen" class="cfg-search-name" data-testid="search-name">{{ chosen }}</span>
  </div>
</template>
