<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed, inject, ref, watch } from 'vue'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { isEmpty } from '../useConfig'
import { FORM_SCOPE } from './scope'

// A mapping with free keys (name → value): one row per pair.  `valueSpec`
// is the spec of each value; `keySpec` the spec of each key (with choices:
// a dropdown of the keys not used yet; with choices_from: the values of a
// field of the items of a list elsewhere in the form, e.g. the period names).
// `itemLabel` names one pair in the buttons ("+ Add price").
interface Row { key: string, value: unknown }

const props = withDefaults(defineProps<{
  valueSpec?: ParamSpec
  keySpec?: ParamSpec | null
  modelValue?: unknown
  /** Default: "name". */
  keyLabel?: string
  /** Default: "entry". */
  itemLabel?: string
  /** Default: "value". */
  valueLabel?: string
}>(), { valueSpec: () => ({ kind: 'any' }), keySpec: null, modelValue: undefined, keyLabel: '', itemLabel: '', valueLabel: '' })
const emit = defineEmits<{ 'update:modelValue': [value: Record<string, unknown> | undefined] }>()

// Rows are kept locally so a pair can be typed key first, value second.
const rows = ref<Row[]>([])
const asObject = (list: Row[]) => Object.fromEntries(
  list.filter(r => r.key.trim() && !(isEmpty(r.value) && r.value !== false && r.value !== 0))
    .map(r => [r.key.trim(), r.value]))
watch(() => props.modelValue, (v) => {
  const incoming = v && typeof v === 'object' ? v : {}
  if (JSON.stringify(asObject(rows.value)) !== JSON.stringify(incoming)) {
    rows.value = Object.entries(incoming).map(([key, value]) => ({ key, value }))
  }
}, { immediate: true })
function push() {
  const obj = asObject(rows.value)
  emit('update:modelValue', Object.keys(obj).length ? obj : undefined)
}
const remove = (i: number) => { rows.value.splice(i, 1); push() }
const add = () => rows.value.push({ key: '', value: undefined })
const scope = inject(FORM_SCOPE, null)
const choices = computed<string[] | null>(() => {
  const from = props.keySpec?.choices_from as { list: string, field: string } | undefined
  if (!from) return props.keySpec?.choices ?? null
  const list = scope?.lookup(from.list, Array.isArray)
  return (Array.isArray(list) ? list as (Record<string, unknown> | null)[] : []).map(item => item?.[from.field])
    .filter(v => v != null && v !== '').map(String)
})
const keyChoices = (i: number) => (choices.value ?? [])
  .filter(c => c === rows.value[i].key || !rows.value.some(r => r.key === c))
const keyLabelOf = (c: string) => (props.keySpec?.choice_labels?.[c] != null ? backendText(props.keySpec.choice_labels[c]) : c)
const keyText = computed(() => props.keyLabel || t('settings.map.key'))
const itemText = computed(() => props.itemLabel || t('settings.map.item'))
const valueText = computed(() => props.valueLabel || t('settings.map.value'))
const keyName = computed(() => (props.keySpec?.label ? backendText(props.keySpec.label) : keyText.value).toLowerCase())
/** The entity domains a key may be of (a key that is an entity). */
const keyDomains = computed(() => (props.keySpec?.domains ?? []) as string[])
</script>

<template>
  <div class="cfg-list-editor">
    <div v-for="(row, i) in rows" :key="i" class="cfg-list-row cfg-map-row">
      <select v-if="choices" v-model="row.key" :aria-label="$t('settings.list.numbered', { item: keyName, n: i + 1 })" @change="push">
        <option value="" disabled>{{ $t('settings.map.choose', { key: keyName }) }}</option>
        <option v-for="c in keyChoices(i)" :key="c" :value="c">{{ keyLabelOf(c) }}</option>
        <option v-if="row.key && !choices.includes(row.key)" :value="row.key">{{ $t('settings.field.unknown', { value: row.key }) }}</option>
      </select>
      <EntityPicker v-else-if="keySpec?.entity" :model-value="row.key || undefined" :domains="keyDomains"
                    :aria-label="$t('settings.list.numbered', { item: keyText, n: i + 1 })" @update:model-value="row.key = $event ?? ''; push()" />
      <input v-else type="text" v-model="row.key" :placeholder="keyText" :aria-label="$t('settings.list.numbered', { item: keyText, n: i + 1 })"
             autocapitalize="off" spellcheck="false" @input="push" />
      <span class="cfg-map-arrow">→</span>
      <FieldInput :spec="valueSpec" :model-value="row.value" :aria-label="$t('settings.list.numbered', { item: valueText, n: i + 1 })"
                  @update:model-value="row.value = $event; push()" />
      <button type="button" class="btn btn-danger btn-icon" :title="$t('settings.list.remove', { item: itemText })" :aria-label="$t('settings.list.removeNumbered', { item: itemText, n: i + 1 })" @click="remove(i)">✕</button>
    </div>
    <button type="button" class="btn btn-neutral cfg-mini" @click="add">{{ $t('settings.list.add', { item: itemText }) }}</button>
  </div>
</template>
