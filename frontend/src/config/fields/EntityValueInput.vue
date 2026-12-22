<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed, inject } from 'vue'
import { t } from '../../i18n'
import { useConfig } from '../useConfig'
import { FORM_SCOPE } from './scope'

// A value that depends on an entity chosen in another field of the same (or
// an enclosing) form:
//   spec.options_from { entity, attribute }  one of the values listed in that
//                                            attribute (a select's options, a
//                                            climate's hvac_modes, …)
//   spec.attribute_of  entity-field          an attribute name of the entity
// Suggestions only: any text can be typed.
const props = withDefaults(defineProps<{
  spec: ParamSpec
  modelValue?: unknown
  ariaLabel?: string | null
}>(), { modelValue: undefined, ariaLabel: null })
defineEmits<{ 'update:modelValue': [value: unknown] }>()

const { entities } = useConfig()
const scope = inject(FORM_SCOPE, null)
const optionsFrom = computed(() => props.spec.options_from as { entity: string, attribute: string } | undefined)
const attributeOf = computed(() => props.spec.attribute_of as string | undefined)
const entityKey = computed(() => optionsFrom.value?.entity ?? attributeOf.value ?? '')
const entityId = computed(() => scope?.lookup(entityKey.value))
const entity = computed(() => entities.value.find(e => e.entity_id === entityId.value) ?? null)
const items = computed<{ value: string }[]>(() => {
  const e = entity.value
  if (!e) return []
  if (attributeOf.value) return ((e.attributes ?? []) as string[]).map(a => ({ value: a }))
  const options = (e.options ?? {}) as Record<string, string[]>
  return (options[optionsFrom.value?.attribute ?? ''] ?? []).map(o => ({ value: o }))
})
const hint = computed(() => (entity.value
  ? (items.value.length ? t('settings.entity.optionsOf', { name: entity.value.name || entity.value.entity_id }) : '')
  : (entityId.value ? '' : t('settings.entity.chooseFirst', { key: entityKey.value }))))
</script>

<template>
  <span class="cfg-entity">
    <Combobox :model-value="modelValue" :items="items" :aria-label="ariaLabel"
              :placeholder="items.length ? $t('settings.entity.chooseOrType') : ''"
              @update:model-value="$emit('update:modelValue', $event)" />
    <span v-if="hint" class="cfg-entity-name">{{ hint }}</span>
  </span>
</template>
