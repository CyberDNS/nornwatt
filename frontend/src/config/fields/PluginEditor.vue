<script setup lang="ts">
import type { ParamSpec, PluginInfo, Specs } from '../../api'
import type { PluginKind } from '../useConfig'
import { computed } from 'vue'
import { backendText } from '../../i18n/backend'
import { clone, useConfig } from '../useConfig'
import { valueOf } from './dom'

// Something configured through a plugin: a `type` dropdown and, below it, the
// form for that plugin's settings.  v-model is the flat mapping written to
// config.yaml: { type, ...settings }.  Used for tariffs, forecasts and a
// forecast's fallback.
//
// A tariff is a purchase or a feed-in tariff (`direction`, a common key):
// that is asked first, and only the types offering it are listed; settings
// for the other direction (`when: {direction: …}`) are hidden.
type Value = Record<string, unknown> & { type?: string, direction?: string }

const props = withDefaults(defineProps<{
  /** 'tariff' | 'forecast' */
  kind: PluginKind
  /** Forecasts: 'system' | 'device'. */
  scope?: string
  modelValue?: unknown
  optional?: boolean
  /** Extra specs every entry accepts. */
  common?: Specs
  /** Default: "Type". */
  typeLabel?: string
}>(), { scope: '', modelValue: undefined, optional: false, common: () => ({}), typeLabel: '' })
const emit = defineEmits<{ 'update:modelValue': [value: Value | undefined] }>()

const cfg = useConfig()
const value = computed<Value>(() => (props.modelValue && typeof props.modelValue === 'object' ? props.modelValue as Value : {}))
const directionSpec = computed<ParamSpec | null>(() => props.common?.direction ?? null)
const direction = computed(() => (value.value.direction ?? directionSpec.value?.default ?? null) as string | null)
const directionsOf = (p: PluginInfo) => (p.directions ?? []) as string[]
const offers = (p: PluginInfo) => !directionSpec.value || !directionsOf(p).length || directionsOf(p).includes(direction.value ?? '')
const options = computed(() => cfg.plugins(props.kind, props.scope).filter(offers))
const plugin = computed(() => cfg.plugins(props.kind).find(p => p.type === value.value.type) ?? null)
const specs = computed<Specs | null>(() => {
  if (!plugin.value?.settings) return null
  const { direction: _, ...common } = props.common ?? {}
  return { ...plugin.value.settings, ...common }
})
// The direction is edited above the type, not in the settings form.
const settings = computed(() => {
  const { type: _type, direction: _, ...rest } = value.value
  return rest
})
const context = computed(() => (directionSpec.value ? { direction: direction.value } : {}))
function setDirection(d: string) {
  const next = { ...value.value }
  if (!d || d === directionSpec.value?.default) delete next.direction
  else next.direction = d
  // A type that does not offer it goes, and so do the other direction's settings.
  const p = cfg.plugins(props.kind).find(p => p.type === next.type)
  if (p && directionsOf(p).length && !directionsOf(p).includes(d)) {
    return emit('update:modelValue', next.direction ? { direction: next.direction } : undefined)
  }
  const all: Specs = { ...(p?.settings ?? {}), ...(props.common ?? {}) }
  for (const [k, spec] of Object.entries(all)) {
    if (spec.when && 'direction' in spec.when && k in next
      && !([] as unknown[]).concat(spec.when.direction).includes(d)) delete next[k]
  }
  emit('update:modelValue', next)
}
function setType(type: string) {
  if (!type) return emit('update:modelValue', undefined)
  // Keep the settings the new plugin also has.
  const next = cfg.plugins(props.kind).find(p => p.type === type)
  const allowed = next?.settings ? { ...next.settings, ...props.common } : null
  const kept: Value = Object.fromEntries(Object.entries(settings.value).filter(([k]) => !allowed || k in allowed))
  if (value.value.direction) kept.direction = value.value.direction
  // Settings with an example to start from (spec.initial) get it when empty.
  const initial = Object.fromEntries(Object.entries(next?.settings ?? {})
    .filter(([k, s]) => s.initial != null && kept[k] == null).map(([k, s]) => [k, clone(s.initial)]))
  emit('update:modelValue', { type, ...initial, ...kept })
}
const setSettings = (s: Record<string, unknown> | undefined) => emit('update:modelValue', {
  type: value.value.type, ...(value.value.direction ? { direction: value.value.direction } : {}), ...(s ?? {}),
})
</script>

<template>
  <div class="cfg-plugin">
    <div class="cfg-grid">
      <div v-if="directionSpec" class="cfg-field cfg-wide">
        <div class="cfg-label">
          <span class="cfg-name">{{ backendText(directionSpec.label) }}<span class="cfg-req">*</span></span>
          <div class="cfg-segmented" role="radiogroup" :aria-label="backendText(directionSpec.label)">
            <button v-for="c in directionSpec.choices" :key="c" type="button" role="radio" :aria-checked="direction === c"
                    :class="['cfg-segment', { 'is-on': direction === c }]" @click="setDirection(c)">
              {{ directionSpec.choice_labels?.[c] != null ? backendText(directionSpec.choice_labels[c]) : c }}
            </button>
          </div>
        </div>
        <div class="cfg-hint">{{ backendText(directionSpec.description) }} · <code class="cfg-key">{{ `direction: ${direction}` }}</code></div>
      </div>
      <div class="cfg-field">
        <label class="cfg-label"><span class="cfg-name">{{ typeLabel || $t('settings.plugin.type') }}<span v-if="!optional" class="cfg-req">*</span></span>
          <select :value="value.type ?? ''" @change="setType(valueOf($event))">
            <option value="" :disabled="!optional">{{ optional ? $t('settings.none') : $t('settings.choose') }}</option>
            <option v-for="p in options" :key="p.type" :value="p.type">{{ backendText(p.title) }}</option>
            <option v-if="value.type && !options.some(p => p.type === value.type)" :value="value.type">{{ $t('settings.field.unknown', { value: value.type }) }}</option>
          </select>
        </label>
        <div class="cfg-hint">{{ backendText(plugin?.description) }}<template v-if="plugin?.description && value.type"> · </template><code v-if="value.type" class="cfg-key">{{ `type: ${value.type}` }}</code></div>
      </div>
    </div>
    <SchemaForm v-if="specs" :specs="specs" :model-value="settings" :key-prefix="value.type + ':'" extras
                :context="context" @update:model-value="setSettings" />
    <JsonEditor v-else-if="value.type" kind="dict" :model-value="settings" @update:model-value="setSettings" />
  </div>
</template>
