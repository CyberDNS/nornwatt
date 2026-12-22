<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed } from 'vue'
import { checkedOf, valueOf } from './dom'
import { defaultMark, inheritedPlaceholder } from './inherited'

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
const placeholder = computed(() => inheritedPlaceholder(props.spec))
const mark = computed(() => defaultMark(props.spec))
const label = computed(() => props.ariaLabel ?? undefined)
/** Choices shown but not offered, each with the reason. */
const disabled = computed(() => (props.spec.choice_disabled ?? {}) as Record<string, string>)
const set = (v: unknown) => emit('update:modelValue', v)
// Dropdowns offer the real values only; the default is marked and shown
// while nothing is set.  Picking it leaves the key out of the file.
const pick = (v: unknown) => set(v === '' || v === props.spec.default ? undefined : v)

function setNumber(text: string) {
  if (text === '' || text == null) return set(undefined)
  const n = Number(text)
  set(Number.isNaN(n) ? text : n)
}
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
      {{ spec.choice_labels?.[c] ?? c }}
    </button>
  </div>
  <select v-else-if="kind === 'choice'" :value="modelValue ?? spec.default ?? ''" :aria-label="label"
          @change="pick(valueOf($event))">
    <option v-if="spec.default == null" value="">{{ spec.required ? '— choose' : '— not set' }}</option>
    <option v-for="c in spec.choices" :key="c" :value="c" :disabled="!!disabled[c]">{{ spec.choice_labels?.[c] ?? c }}{{ c === spec.default ? mark : '' }}{{ disabled[c] ? ` (${disabled[c]})` : '' }}</option>
    <option v-if="modelValue != null && !spec.choices?.includes(String(modelValue))" :value="modelValue">{{ modelValue }} (invalid)</option>
  </select>
  <input v-else-if="kind === 'checkbox'" type="checkbox" class="cfg-check" :checked="!!(modelValue ?? spec.default)" :aria-label="label"
         @change="set(checkedOf($event) ? true : undefined)" />
  <select v-else-if="kind === 'bool'" :value="String(modelValue ?? spec.default ?? '')" :aria-label="label"
          @change="pick(valueOf($event) === '' ? '' : valueOf($event) === 'true')">
    <option v-if="spec.default == null" value="">— not set</option>
    <option value="true">yes{{ spec.default === true ? mark : '' }}</option>
    <option value="false">no{{ spec.default === false ? mark : '' }}</option>
  </select>
  <input v-else-if="kind === 'number'" type="number" step="any" inputmode="decimal" :aria-label="label"
         :value="modelValue ?? ''" :placeholder="placeholder" :min="spec.minimum ?? undefined" :max="spec.maximum ?? undefined"
         @input="setNumber(valueOf($event))" />
  <input v-else type="text" :value="text" :placeholder="placeholder" :aria-label="label"
         autocapitalize="off" spellcheck="false" @input="setText(valueOf($event))" />
</template>
