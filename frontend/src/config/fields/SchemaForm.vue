<script setup lang="ts">
import type { ParamSpec, Specs } from '../../api'
import { computed, inject, provide, reactive } from 'vue'
import { isEmpty } from '../useConfig'
import { EXPERT_PAGE, FOCUS_FIELD, FORM_PART, FORM_SCOPE } from './scope'
import { inPart } from './part'
import { applies, selected, holds } from './when'

// A grid of fields for a mapping described by `specs` ({ key: spec }).
// v-model is the mapping itself; empty values are dropped, and an entirely
// empty mapping is emitted as undefined.  Keys the specs do not know are kept
// and, with `extras`, shown in a raw editor ("other settings").
//
// Which fields show:
//   spec.when      only while the named sibling fields have the given values
//                  (`context` adds values from outside this mapping)
//   spec.advanced  under "Expert settings", closed, with the number of changed ones
//   spec.legacy    only where the file already uses it
//   spec.hidden    never (kept in the file as it is)
//   spec.widget 'part_of:<key>'  never on its own: the editor of field <key>
//                  edits it too (through the scope's update)
//   spec.selector  a switch between alternative sets of fields (one entity or
//                  import + export): never written to the file; its value is
//                  the choice whose fields are set, else what was picked here,
//                  else its default
// A field that holds a value is always shown, so it can be seen and cleared;
// changing a choice drops the values of the fields that no longer apply.
type Values = Record<string, unknown>

const props = withDefaults(defineProps<{
  specs: Specs
  modelValue?: unknown
  selfId?: string
  extras?: boolean
  /** Default: "other settings". */
  extrasLabel?: string
  keyPrefix?: string
  context?: Values
  showKeys?: boolean
  /** Only the everyday or only the expert settings (the others are shown elsewhere); default: both, the expert ones folded. */
  part?: 'main' | 'expert'
  /** Only the settings of this group (ParamSpec.group; '' = those without one). */
  group?: string
}>(), { modelValue: undefined, selfId: '', extras: false, extrasLabel: '', keyPrefix: '', context: () => ({}), showKeys: true, part: undefined, group: undefined })
const emit = defineEmits<{ 'update:modelValue': [value: Values | undefined] }>()

const values = computed<Values>(() => (props.modelValue && typeof props.modelValue === 'object' ? props.modelValue as Values : {}))
// Fields inside can look up values of this form and the forms around it.
const parentScope = inject(FORM_SCOPE, null)
provide(FORM_SCOPE, {
  lookup: (key, accept = () => true) => (key in values.value && accept(values.value[key]) ? values.value[key]
    : key in props.context && accept(props.context[key]) ? props.context[key] : parentScope?.lookup(key, accept)),
  // Several fields of this mapping at once (undefined removes one).
  update: patch => emitValues({ ...values.value, ...patch }),
})
const extra = computed(() => Object.fromEntries(
  Object.entries(values.value).filter(([k]) => !(k in props.specs))))
// Choices of the selectors made here while none of their fields is set.
const picked = reactive<Values>({})
const selectorNames = computed(() => Object.keys(props.specs).filter(k => props.specs[k].selector))
function withSelectors(vals: Values): Values {
  const out = { ...props.context, ...vals }
  for (const k of selectorNames.value) out[k] = selected(k, vals, props.specs, picked[k])
  return out
}
const shown = computed(() => withSelectors(values.value))
function emitValues(next: Values) {
  const cleaned = Object.fromEntries(Object.entries(next).filter(([, v]) => !isEmpty(v) || v === false || v === 0))
  emit('update:modelValue', Object.keys(cleaned).length ? cleaned : undefined)
}
function set(key: string, v: unknown) {
  const selector = props.specs[key]?.selector
  const next = { ...values.value }
  if (selector) picked[key] = v ?? props.specs[key].default
  else next[key] = v
  // Settings that only applied to the previous choice go with it.
  const now = selector ? { ...withSelectors(next), [key]: picked[key] } : withSelectors(next)
  for (const [name, spec] of Object.entries(props.specs)) {
    if (spec.when && key in spec.when && !applies(spec, now, props.specs)) delete next[name]
  }
  emitValues(next)
}
function setExtra(obj: unknown) {
  const known = Object.fromEntries(Object.entries(values.value).filter(([k]) => k in props.specs))
  emitValues({ ...known, ...((obj ?? {}) as Values) })
}
const isSet = (name: string) => !props.specs[name]?.selector && holds(values.value[name])
const visible = computed<[string, ParamSpec][]>(() => Object.entries(props.specs).filter(([name, spec]) =>
  !spec.hidden && (props.group === undefined || (spec.group ?? '') === props.group) && !spec.widget?.startsWith('part_of:') && (isSet(name) || (!spec.legacy && applies(spec, shown.value, props.specs)))))
// A selector shows its derived value; everything else the file's.
const valueOf = (name: string) => (props.specs[name]?.selector ? shown.value[name] : values.value[name])
provide(FORM_PART, computed(() => props.part))
const main = computed(() => visible.value.filter(([, spec]) => (props.part ? inPart(spec, props.part) : !spec.advanced)))
const advanced = computed(() => (props.part ? [] : visible.value.filter(([, spec]) => spec.advanced)))
// The config.yaml key belongs to the expert settings: named there, and on the
// expert pages.
const expertPage = inject(EXPERT_PAGE, null)
const mainKeys = computed(() => props.showKeys && (props.part === 'expert' || !!expertPage?.value))
// A link to a folded setting opens the fold.
const focus = inject(FOCUS_FIELD, null)
const focused = computed(() => advanced.value.some(([name]) => name === focus?.value))
const advancedSet = computed(() => advanced.value.filter(([name]) => isSet(name)).length)
</script>

<template>
  <div class="cfg-schema-form">
    <div v-if="main.length" class="cfg-grid">
      <SchemaField v-for="[name, spec] in main" :key="keyPrefix + name" :name="name" :spec="spec" :show-key="mainKeys"
                   :model-value="valueOf(name)" :self-id="selfId" @update:model-value="set(name, $event)" />
    </div>
    <details v-if="advanced.length" class="cfg-advanced" :open="focused">
      <summary>{{ $t('settings.form.more') }}<span v-if="advancedSet" class="cfg-count">{{ $t('settings.form.countSet', { n: advancedSet }) }}</span></summary>
      <div class="cfg-grid">
        <SchemaField v-for="[name, spec] in advanced" :key="keyPrefix + name" :name="name" :spec="spec" :show-key="showKeys"
                     :model-value="valueOf(name)" :self-id="selfId" @update:model-value="set(name, $event)" />
      </div>
    </details>
    <div v-if="extras && part !== 'main' && Object.keys(extra).length" class="cfg-field">
      <div class="cfg-label" role="group" :aria-label="extrasLabel || $t('settings.form.extras')">
        <span class="cfg-name">{{ extrasLabel || $t('settings.form.extras') }}</span>
        <span class="cfg-hint">{{ $t('settings.form.extrasHint') }}</span>
        <JsonEditor kind="dict" :model-value="extra" :aria-label="extrasLabel || $t('settings.form.extras')" @update:model-value="setExtra" />
      </div>
    </div>
  </div>
</template>
