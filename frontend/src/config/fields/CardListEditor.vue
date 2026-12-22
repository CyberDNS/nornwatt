<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed } from 'vue'
import { valueOf } from './dom'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { capitalize, itemLabelOf, summaryOf } from './items'

// A list of records whose fields hold other lists (a period with its time
// windows, a season with its prices): one card per record, titled with its
// number and summary, with the record's own form inside.  Every button names
// what it adds or removes ("+ Add period", "Remove period"), so nested lists
// stay apart.
//
// Item fields with widget "exclusive" (a yes/no only one item may have, e.g.
// the period for all other times) are not part of the cards: one dropdown
// below them picks the item.
type Row = Record<string, unknown> | null | undefined

const props = withDefaults(defineProps<{
  /** The list's spec (items.fields = the record). */
  spec: ParamSpec
  modelValue?: unknown
  selfId?: string
}>(), { modelValue: undefined, selfId: '' })
const emit = defineEmits<{ 'update:modelValue': [value: Row[] | undefined] }>()

const rows = computed<Row[]>(() => (Array.isArray(props.modelValue) ? props.modelValue : []))
const itemSpec = computed<ParamSpec>(() => props.spec.items ?? {})
const item = computed(() => itemLabelOf(props.spec))
const exclusive = computed(() => Object.entries(itemSpec.value.fields ?? {}).filter(([, s]) => s.widget === 'exclusive'))
const formSpecs = computed(() => Object.fromEntries(
  Object.entries(itemSpec.value.fields ?? {}).filter(([, s]) => s.widget !== 'exclusive')))
const emitRows = (next: Row[]) => emit('update:modelValue', next.length ? next : undefined)
const titleOf = (row: Row) => summaryOf(itemSpec.value, row)
const numbered = (i: number) => t('settings.list.numbered', { item: capitalize(item.value), n: i + 1 })
const nameOf = (row: Row, i: number) => (row?.name ? String(row.name) : numbered(i))

// The card's form edits the record without the exclusive fields.
const formValue = (row: Row) => Object.fromEntries(Object.entries(row ?? {}).filter(([k]) => !exclusive.value.some(([n]) => n === k)))
function setRow(i: number, v: Row) {
  emitRows(rows.value.map((r, n) => {
    if (n !== i) return r
    const kept = Object.fromEntries(Object.entries(r ?? {}).filter(([k]) => exclusive.value.some(([n]) => n === k)))
    return { ...(v ?? {}), ...kept }
  }))
}
const remove = (i: number) => emitRows(rows.value.filter((_, n) => n !== i))
const add = () => emit('update:modelValue', [...rows.value, {}])
function move(i: number, by: number) {
  const j = i + by
  if (j < 0 || j >= rows.value.length) return
  const next = [...rows.value]
  ;[next[i], next[j]] = [next[j], next[i]]
  emitRows(next)
}

const chosen = (key: string) => rows.value.findIndex(r => r?.[key])
function choose(key: string, index: string) {
  emitRows(rows.value.map((r, n) => {
    const next = { ...(r ?? {}) }
    if (String(n) === index) next[key] = true
    else delete next[key]
    return next
  }))
}
</script>

<template>
  <div class="cfg-cards">
    <section v-for="(row, i) in rows" :key="i" class="cfg-card" :aria-label="numbered(i)">
      <header class="cfg-card-head">
        <span class="cfg-card-title">{{ numbered(i) }}<span v-if="titleOf(row)" class="cfg-card-summary"> · {{ titleOf(row) }}</span></span>
        <span class="ev-actions-spacer"></span>
        <template v-if="rows.length > 1">
          <button type="button" class="btn btn-neutral btn-icon" :disabled="i === 0" :title="$t('settings.list.moveItemUp', { item })" :aria-label="$t('settings.list.moveNumberedUp', { item, n: i + 1 })" @click="move(i, -1)">↑</button>
          <button type="button" class="btn btn-neutral btn-icon" :disabled="i === rows.length - 1" :title="$t('settings.list.moveItemDown', { item })" :aria-label="$t('settings.list.moveNumberedDown', { item, n: i + 1 })" @click="move(i, 1)">↓</button>
        </template>
        <button type="button" class="btn btn-danger cfg-mini" :aria-label="$t('settings.list.removeNumbered', { item, n: i + 1 })" @click="remove(i)">{{ $t('settings.list.remove', { item }) }}</button>
      </header>
      <SchemaForm :specs="formSpecs" :model-value="formValue(row)" :self-id="selfId" :show-keys="false"
                  @update:model-value="setRow(i, $event)" />
    </section>
    <button type="button" class="btn btn-neutral cfg-card-add" @click="add">{{ $t('settings.list.add', { item }) }}</button>
    <div v-for="[key, s] in exclusive" :key="key" class="cfg-field cfg-card-exclusive">
      <label class="cfg-label"><span class="cfg-name">{{ s.label ? backendText(s.label) : key }}</span>
        <select :value="String(chosen(key))" @change="choose(key, valueOf($event))">
          <option value="-1">{{ $t('settings.none') }}</option>
          <option v-for="(row, i) in rows" :key="i" :value="String(i)">{{ nameOf(row, i) }}</option>
        </select>
      </label>
      <div v-if="s.description" class="cfg-hint">{{ backendText(s.description) }} · <code class="cfg-key">{{ `${key}: ${true}` }}</code></div>
    </div>
  </div>
</template>
