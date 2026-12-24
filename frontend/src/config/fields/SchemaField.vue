<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed, inject, onMounted, ref } from 'vue'
import { backendText } from '../../i18n/backend'
import { editorFor, WIDE } from './editors'
import { FOCUS_FIELD, FORM_SCOPE } from './scope'
import { shownLabel, shownLimit, specUnit } from './units'

// One labelled form field: the spec's label, the editor for the spec, and a
// hint built from the description and limits that ends with the config.yaml key.
const props = withDefaults(defineProps<{
  name: string
  spec: ParamSpec
  modelValue?: unknown
  selfId?: string
  /** Name the config.yaml key and the limits in the hint (expert settings). */
  showKey?: boolean
}>(), { modelValue: undefined, selfId: '', showKey: true })
defineEmits<{ 'update:modelValue': [value: unknown] }>()

const editor = computed(() => editorFor(props.spec, props.modelValue))
// A selector heads its own row, above the fields it switches.
const wide = computed(() => WIDE.has(editor.value) || !!props.spec.selector)
// A setting in °C or km names and limits itself in the installation's units.
const scope = inject(FORM_SCOPE, null)
const unit = computed(() => specUnit(props.spec, scope))
const label = computed(() => (props.spec.label ? backendText(props.spec.label) : props.name))
const title = computed(() => shownLabel(label.value, unit.value))
const hint = computed(() => {
  const s = props.spec
  const parts: string[] = []
  if (s.description) parts.push(backendText(s.description))
  const lo = s.minimum != null ? `${s.exclusive_minimum ? '>' : '≥'} ${shownLimit(s.minimum, unit.value)}` : null
  const hi = s.maximum != null ? `≤ ${shownLimit(s.maximum, unit.value)}` : null
  // Limits go with the expert settings; a value outside them is reported either way.
  if (props.showKey && (lo || hi)) parts.push([lo, hi].filter(Boolean).join(', '))
  return parts.join(' · ')
})
// The setting a link led to: scrolled to and marked.
const focus = inject(FOCUS_FIELD, null)
const focused = computed(() => focus?.value === props.name)
const root = ref<HTMLElement | null>(null)
onMounted(() => { if (focused.value) setTimeout(() => root.value?.scrollIntoView?.({ block: 'center' }), 50) })
// Compound editors are a group of controls, not one control to label.
const group = computed(() => wide.value || ['secret', 'entity', 'entity-value', 'time', 'month_day', 'weekdays', 'swatch'].includes(editor.value) || !!props.spec.selector)
</script>

<template>
  <div ref="root" :class="['cfg-field', { 'cfg-wide': wide, 'cfg-focus': focused }]">
    <component :is="group ? 'div' : 'label'" class="cfg-label" :role="group ? 'group' : null" :aria-label="group ? label : null">
      <span class="cfg-name">{{ title }}<span v-if="spec.required" class="cfg-req" :title="$t('settings.required')">*</span>
        <span v-if="spec.restart" class="pill pill-warn cfg-flag">{{ $t('settings.field.restart') }}</span>
      </span>
      <span v-if="wide" class="cfg-hint">{{ hint }}<template v-if="hint && showKey"> · </template><code v-if="showKey" class="cfg-key">{{ name }}</code></span>
      <FieldInput :spec="spec" :name="name" :model-value="modelValue" :self-id="selfId" :aria-label="group ? label : null"
                  @update:model-value="$emit('update:modelValue', $event)" />
    </component>
    <div v-if="!wide && (hint || showKey)" class="cfg-hint">{{ hint }}<template v-if="hint && showKey"> · </template><code v-if="showKey" class="cfg-key">{{ name }}</code></div>
  </div>
</template>
