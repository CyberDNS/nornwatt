<script setup lang="ts">
import type { ParamSpec, Specs } from '../../api'
import { computed } from 'vue'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { isEmpty } from '../useConfig'
import { applies } from './when'

// A list of records as a table: one column per field of `fields`
// ({ key: spec }), one row per record.  Used for charge curves, PV planes,
// time windows, exclusion rules.  `itemLabel` names one row in the buttons
// ("+ Add time window").  A field whose `when` does not hold for its row is
// left empty and dropped from the row (e.g. from/to of an all-day window).
type Row = Record<string, unknown> | null | undefined

const props = withDefaults(defineProps<{
  fields: Specs
  modelValue?: unknown
  selfId?: string
  /** Default: "row". */
  itemLabel?: string
}>(), { modelValue: undefined, selfId: '', itemLabel: '' })
const emit = defineEmits<{ 'update:modelValue': [value: Row[] | undefined] }>()

const item = computed(() => props.itemLabel || t('settings.list.row'))
const labelOf = (spec: ParamSpec, key: string | number) => (spec.label ? backendText(spec.label) : String(key))
const rows = computed<Row[]>(() => (Array.isArray(props.modelValue) ? props.modelValue : []))
const emitRows = (next: Row[]) => emit('update:modelValue', next.length ? next : undefined)
const shows = (spec: ParamSpec, row: Row) => applies(spec, row ?? {}, props.fields)
function setCell(i: number, key: string, v: unknown) {
  emitRows(rows.value.map((r, n) => {
    if (n !== i) return r
    const next = { ...r, [key]: v }
    if (isEmpty(v) && v !== false && v !== 0) delete next[key]
    for (const [name, spec] of Object.entries(props.fields)) {
      if (spec.when && key in spec.when && !applies(spec, next, props.fields)) delete next[name]
    }
    return next
  }))
}
const remove = (i: number) => emitRows(rows.value.filter((_, n) => n !== i))
const add = () => emit('update:modelValue', [...rows.value, {}])
</script>

<template>
  <div class="cfg-table-wrap">
    <table v-if="rows.length" class="cfg-table">
      <thead>
        <tr>
          <th v-for="(spec, key) in fields" :key="key" :title="spec.description ? backendText(spec.description) : undefined">
            {{ labelOf(spec, key) }}<span v-if="spec.required" class="cfg-req">*</span>
          </th>
          <th class="cfg-table-act"></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, i) in rows" :key="i">
          <td v-for="(spec, key) in fields" :key="key" :data-label="labelOf(spec, key)"
              :class="{ 'cfg-table-off': !shows(spec, row) && row?.[key] == null }">
            <FieldInput v-if="shows(spec, row) || row?.[key] != null" :spec="spec" :model-value="row?.[key]" :self-id="selfId"
                        :aria-label="$t('settings.table.cell', { field: labelOf(spec, key), item, n: i + 1 })"
                        @update:model-value="setCell(i, key, $event)" />
            <span v-else class="cfg-hint">—</span>
          </td>
          <td class="cfg-table-act">
            <button type="button" class="btn btn-danger btn-icon" :title="$t('settings.list.remove', { item })" :aria-label="$t('settings.list.removeNumbered', { item, n: i + 1 })" @click="remove(i)">✕</button>
          </td>
        </tr>
      </tbody>
    </table>
    <button type="button" class="btn btn-neutral cfg-mini" @click="add">{{ $t('settings.list.add', { item }) }}</button>
  </div>
</template>
