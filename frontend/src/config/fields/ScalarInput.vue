<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed, inject } from 'vue'
import NumberInput from '../../components/NumberInput.vue'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { fmtInput, toShownIn } from '../../lib/format'
import { checkedOf, valueOf } from './dom'
import { defaultMark, inheritedPlaceholder } from './inherited'
import { FORM_SCOPE } from './scope'
import { specQuantity, specUnit } from './units'

// A single value: text, number, yes/no or one of a few choices, depending on
// the spec (`choice_disabled`: choices shown but not offered, with the reason).  Emits undefined when empty or when the default is chosen (the
// key is then left out of the file and the default applies).
const props = withDefaults(defineProps<{
  spec: ParamSpec
  modelValue?: unknown
  ariaLabel?: string | null
}>(), { modelValue: undefined, ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const kind = computed(() => {
  const s = props.spec
  if (s.selector) return 'segmented'
  if (s.choices) return 'choice'
  if (s.widget === 'checkbox' || s.widget === 'exclusive') return 'checkbox'
  if (s.kind === 'bool') return 'bool'
  if (s.kind === 'float' || s.kind === 'int') return 'number'
  return 'text'
})
// A number in °C or km is shown and typed in the installation's units.
const scope = inject(FORM_SCOPE, null)
const unit = computed(() => specUnit(props.spec, scope))
const quantity = computed(() => specQuantity(unit.value))
const placeholder = computed(() => {
  const d = props.spec.default
  if (kind.value === 'number' && typeof d === 'number' && !props.spec.default_note) {
    return t('settings.field.defaultValue', { value: fmtInput(quantity.value ? toShownIn(unit.value, d) : d, 4) })
  }
  return inheritedPlaceholder(props.spec)
})
const mark = computed(() => defaultMark(props.spec))
const label = computed(() => props.ariaLabel ?? undefined)
/** How a choice reads. */
const choiceLabel = (c: string) => (props.spec.choice_labels?.[c] != null ? backendText(props.spec.choice_labels[c]) : c)
/** Choices shown but not offered, each with the reason. */
const disabled = computed(() => (props.spec.choice_disabled ?? {}) as Record<string, string>)
const set = (v: unknown) => emit('update:modelValue', v)
// Dropdowns offer the real values only; the default is marked and shown
// while nothing is set.  Picking it leaves the key out of the file.
const pick = (v: unknown) => set(v === '' || v === props.spec.default ? undefined : v)

function setNumber(n: number | null) {
  set(n == null ? undefined : props.spec.kind === 'int' ? Math.round(n) : n)
}
// A number field holds a number; anything else in the file is shown as text.
const numeric = computed(() => (typeof props.modelValue === 'number' ? props.modelValue : null))
// kind "any": numbers stay numbers, lists are written as JSON.
const text = computed(() => {
  const v = props.modelValue
  if (v == null) return ''
  return typeof v === 'object' ? JSON.stringify(v) : String(v)
})
function setText(t: string) {
  if (t === '') return set(undefined)
  if (props.spec.kind === 'any') {
    if (/^-?\d+(\.\d+)?$/.test(t.trim())) return set(Number(t))
    if (/^[[{]/.test(t.trim())) { try { return set(JSON.parse(t)) } catch { /* keep as text */ } }
  }
  set(t)
}
</script>

<template>
  <div v-if="kind === 'segmented'" class="cfg-segmented" role="radiogroup" :aria-label="label">
    <button v-for="c in spec.choices" :key="c" type="button" role="radio" :aria-checked="(modelValue ?? spec.default) === c"
            :class="['cfg-segment', { 'is-on': (modelValue ?? spec.default) === c }]" @click="set(c)">
      {{ choiceLabel(c) }}
    </button>
  </div>
  <select v-else-if="kind === 'choice'" :value="modelValue ?? spec.default ?? ''" :aria-label="label"
          @change="pick(valueOf($event))">
    <option v-if="spec.default == null" value="">{{ spec.required ? $t('settings.choose') : $t('settings.notSet') }}</option>
    <option v-for="c in spec.choices" :key="c" :value="c" :disabled="!!disabled[c]">{{ choiceLabel(c) }}{{ c === spec.default ? mark : '' }}{{ disabled[c] ? ` (${backendText(disabled[c])})` : '' }}</option>
    <option v-if="modelValue != null && !spec.choices?.includes(String(modelValue))" :value="modelValue">{{ $t('settings.field.invalid', { value: String(modelValue) }) }}</option>
  </select>
  <input v-else-if="kind === 'checkbox'" type="checkbox" class="cfg-check" :checked="!!(modelValue ?? spec.default)" :aria-label="label"
         @change="set(checkedOf($event) ? true : undefined)" />
  <select v-else-if="kind === 'bool'" :value="String(modelValue ?? spec.default ?? '')" :aria-label="label"
          @change="pick(valueOf($event) === '' ? '' : valueOf($event) === 'true')">
    <option v-if="spec.default == null" value="">{{ $t('settings.notSet') }}</option>
    <option value="true">{{ $t('settings.field.yes') }}{{ spec.default === true ? mark : '' }}</option>
    <option value="false">{{ $t('settings.field.no') }}{{ spec.default === false ? mark : '' }}</option>
  </select>
  <NumberInput v-else-if="kind === 'number' && (modelValue == null || typeof modelValue === 'number')"
               :model-value="numeric" :quantity="quantity" :decimals="quantity ? 2 : 6" :aria-label="label"
               :placeholder="placeholder" @update:model-value="setNumber" />
  <input v-else-if="kind === 'number'" type="text" :value="text" :placeholder="placeholder" :aria-label="label"
         autocapitalize="off" spellcheck="false" @input="setText(valueOf($event))" />
  <input v-else type="text" :value="text" :placeholder="placeholder" :aria-label="label"
         autocapitalize="off" spellcheck="false" @input="setText(valueOf($event))" />
</template>
