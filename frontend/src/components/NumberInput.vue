<script setup lang="ts">
// The one number field of the UI: a text field with a decimal keyboard that
// shows its value in the installation's format ("2,5" in German) and takes
// either decimal separator (lib/format parseNumber).  With `quantity` the
// value is kept in the internal unit (km, °C) and shown and typed in the
// installation's (miles, °F).  A native number field would follow the
// browser's language instead, and cannot take both separators.
//
// v-model: a number in the internal unit, or null when the field is empty.
// What is not a number is not passed on; the field is marked invalid.
import type { Quantity } from '../lib/format'
import { computed, ref, watch } from 'vue'
import { fmtInput, fromShown, parseNumber, toShown } from '../lib/format'

const props = withDefaults(defineProps<{
  modelValue?: number | null
  quantity?: Quantity | null
  /** Digits after the separator shown at most, and at least. */
  decimals?: number
  minDecimals?: number
  placeholder?: string
  disabled?: boolean
}>(), { modelValue: null, quantity: null, decimals: 6, minDecimals: 0, placeholder: undefined, disabled: false })
const emit = defineEmits<{ 'update:modelValue': [value: number | null] }>()

const shown = (v: number | null | undefined): string =>
  fmtInput(v == null ? null : props.quantity ? toShown(props.quantity, v) : v, props.decimals, props.minDecimals)

const text = ref(shown(props.modelValue))
const invalid = ref(false)
let editing = false
// The value of the text being typed, so the echo of our own emit does not
// rewrite it ("2," stays "2," while the user goes on typing).
let typed: number | null | undefined

const formatted = computed(() => shown(props.modelValue))
watch(formatted, (now) => {
  if (editing && props.modelValue === typed) return
  text.value = now
  invalid.value = false
})

function onInput(e: Event) {
  editing = true
  text.value = (e.target as HTMLInputElement).value
  const n = parseNumber(text.value)
  invalid.value = text.value.trim() !== '' && n == null
  if (invalid.value) return
  // Converted values are kept to 4 decimals: what is typed comes back the same.
  const value = n == null ? null
    : props.quantity ? Math.round(fromShown(props.quantity, n) * 10_000) / 10_000 : n
  typed = value
  emit('update:modelValue', value)
}

function onBlur() {
  editing = false
  if (!invalid.value) text.value = formatted.value
}
</script>

<template>
  <input type="text" inputmode="decimal" autocomplete="off" :value="text" :placeholder="placeholder"
         :disabled="disabled" :aria-invalid="invalid || undefined" :class="{ 'is-invalid': invalid }"
         @input="onInput" @blur="onBlur" />
</template>
