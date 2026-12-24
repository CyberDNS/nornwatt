<script setup lang="ts">
import type { ConfigEntity } from '../../api'
import { computed, inject, ref } from 'vue'
import { t } from '../../i18n'
import { useConfig } from '../useConfig'
import { USED_ENTITIES } from './scope'

// A Home Assistant entity: searchable by friendly name, entity id and area,
// showing each entity's current state.  Only compatible entities are offered:
// of the field's domains and, when the field names units, with one of them
// (entities of `unitFreeDomains` whatever their unit).  "Show all" lifts the
// filter, e.g. for a sensor without a unit.  Free text stays possible.
const props = withDefaults(defineProps<{
  modelValue?: unknown
  placeholder?: string | null
  /** Entity domains to offer (empty: all). */
  domains?: string[]
  /** Units a fitting entity has (empty: any), and domains exempt from them. */
  units?: string[]
  unitFreeDomains?: string[]
  ariaLabel?: string | null
}>(), { modelValue: undefined, placeholder: null, domains: () => [], units: () => [], unitFreeDomains: () => [], ariaLabel: null })
defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { entities: all } = useConfig()
const stateOf = (e: ConfigEntity) => (e.state == null ? '' : `${e.state}${e.unit ? ' ' + e.unit : ''}`)
const showAll = ref(false)
const domainOf = (e: ConfigEntity) => e.entity_id.split('.', 1)[0]
const units = computed(() => props.units.map(u => u.toLowerCase()))
const fits = (e: ConfigEntity) => !units.value.length || props.unitFreeDomains.includes(domainOf(e))
  || units.value.includes(String(e.unit ?? '').toLowerCase())
const inDomain = computed(() => all.value
  .filter(e => !props.domains.length || props.domains.includes(domainOf(e))))
const compatible = computed(() => inDomain.value.filter(fits))
const filtered = computed(() => units.value.length > 0 && compatible.value.length < inDomain.value.length)
// Sensors of the Home Assistant devices this form already reads come first.
const used = inject(USED_ENTITIES, null)
const siblings = computed(() => {
  const ids = new Set(used?.value ?? [])
  return new Set(all.value.filter(e => e.device && ids.has(e.entity_id)).map(e => e.device))
})
const siblingsFirst = (list: ConfigEntity[]) => (siblings.value.size
  ? [...list.filter(e => siblings.value.has(e.device)), ...list.filter(e => !siblings.value.has(e.device))]
  : list)
const items = computed(() => siblingsFirst(showAll.value ? inDomain.value : compatible.value)
  .map(e => ({
    value: e.entity_id,
    label: e.name || e.entity_id,
    detail: e.area ? `${e.entity_id} · ${e.area}` : e.entity_id,
    meta: stateOf(e),
  })))
const hint = computed(() => props.placeholder ?? (props.domains.length
  ? t('settings.entity.searchDomains', { domains: props.domains.slice(0, 2).join(' / ') })
  : t('settings.entity.search')))
const current = computed(() => all.value.find(e => e.entity_id === props.modelValue) ?? null)
const summary = computed(() => {
  const e = current.value
  if (!e) return ''
  return [e.name, e.area, stateOf(e)].filter(Boolean).join(' · ')
})
const unknown = computed(() => !!props.modelValue && all.value.length > 0 && !current.value)
// The chosen entity has another unit than the field expects.
const misfit = computed(() => (current.value && !fits(current.value)
  ? (current.value.unit
    ? t('settings.entity.misfit', { unit: current.value.unit, expected: props.units.join(' / ') })
    : t('settings.entity.misfitNoUnit', { expected: props.units.join(' / ') }))
  : ''))
const hidden = computed(() => inDomain.value.length - compatible.value.length)
</script>

<template>
  <span class="cfg-entity">
    <Combobox :model-value="modelValue" :items="items" :placeholder="hint" :aria-label="ariaLabel"
:empty-text="$t('settings.entity.noMatch')" @update:model-value="$emit('update:modelValue', $event)" />
    <span v-if="summary" class="cfg-entity-name">{{ summary }}</span>
    <span v-else-if="unknown" class="cfg-entity-name warn">{{ $t('settings.entity.notFound') }}</span>
    <span v-if="misfit" class="cfg-entity-name warn">{{ misfit }}</span>
    <button v-if="filtered" type="button" class="cfg-entity-all" @click="showAll = !showAll">
      {{ showAll ? $t('settings.entity.onlyFitting') : $t('settings.entity.showAll', { n: hidden }, hidden) }}
    </button>
  </span>
</template>
