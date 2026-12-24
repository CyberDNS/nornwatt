<script setup lang="ts">
import type { ParamSpec } from '../../api'
import { computed, inject } from 'vue'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { useConfig } from '../useConfig'
import { editorFor } from './editors'
import { itemLabelOf } from './items'
import { FORM_PART, FORM_SCOPE } from './scope'

// The editor for one value, without label or hint (see SchemaField for those).
// Which editor a spec gets: editorFor (fields/editors.ts).  The editor
// components are registered globally (fields/index.ts) because they nest in
// each other.
const props = withDefaults(defineProps<{
  spec: ParamSpec
  modelValue?: unknown
  name?: string
  /** The device being edited (left out of device pickers). */
  selfId?: string
  ariaLabel?: string | null
}>(), { modelValue: undefined, name: '', selfId: '', ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const cfg = useConfig()
const editor = computed(() => editorFor(props.spec, props.modelValue))
const deviceOptions = computed(() => cfg.devices.value
  .filter(d => d.id !== props.selfId && (props.spec.ref?.includes('*') || props.spec.ref?.includes(d.category)))
  .map(d => ({ value: d.id, label: `${d.label} (${d.id})` })))
// Tariffs of the direction the field takes: its own (spec.tariff 'import' /
// 'export'), or for the base of a tariff the direction of that tariff.
const scope = inject(FORM_SCOPE, null)
const tariffDirection = computed(() => (props.spec.widget === 'base_tariff'
  ? (scope?.lookup('direction') ?? 'import')
  : (typeof props.spec.tariff === 'string' ? props.spec.tariff : null)))
const tariffOptions = computed(() => cfg.tariffEntries.value
  .filter(t => !tariffDirection.value || t.direction === tariffDirection.value)
  .map(t => ({ value: t.id, label: t.id })))
const set = (v: unknown) => emit('update:modelValue', v)
// The fields of an object are in the part of the form it is shown in; those
// of an expert object are all there.
const formPart = inject(FORM_PART, null)
const part = computed(() => (props.spec.advanced ? undefined : formPart?.value))
const itemLabel = computed(() => itemLabelOf(props.spec, editor.value === 'table' ? t('settings.list.row') : t('settings.list.item')))
</script>

<template>
  <SecretPicker v-if="editor === 'secret'" :model-value="modelValue" :suggest="name" :aria-label="ariaLabel" @update:model-value="set" />
  <LoadProfileEditor v-else-if="editor === 'profile'" :model-value="modelValue" @update:model-value="set" />
  <LearningEditor v-else-if="editor === 'learning'" :model-value="modelValue" :kind="spec.widget?.split(':')[1]" @update:model-value="set" />
  <WeekdaysEditor v-else-if="editor === 'weekdays'" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <WeekdaysEditor v-else-if="editor === 'workdays'" :model-value="modelValue" :aria-label="ariaLabel" :unset="[0, 1, 2, 3, 4]" @update:model-value="set" />
  <TimeInput v-else-if="editor === 'time'" :model-value="modelValue" :end="spec.widget === 'time_end'" :aria-label="ariaLabel" @update:model-value="set" />
  <MonthDayInput v-else-if="editor === 'month_day'" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <TradeMarginEditor v-else-if="editor === 'trade_margin'" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <SwatchPicker v-else-if="editor === 'swatch'" :spec="spec" :model-value="modelValue" :self-id="selfId" :aria-label="ariaLabel" @update:model-value="set" />
  <HolidayPlaceEditor v-else-if="editor === 'holiday_place'" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <SearchPicker v-else-if="editor === 'search'" :spec="spec" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <NotifyTargetPicker v-else-if="editor === 'notify_target'" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <TouPeriodsEditor v-else-if="editor === 'tou_periods'" :spec="spec" :model-value="modelValue" :self-id="selfId" @update:model-value="set" />
  <CardListEditor v-else-if="editor === 'cards'" :spec="spec" :model-value="modelValue" :self-id="selfId" @update:model-value="set" />
  <PluginEditor v-else-if="editor === 'plugin'" :kind="spec.plugin" scope="device" optional :model-value="modelValue" @update:model-value="set" />
  <OptionSelect v-else-if="editor === 'device'" :options="deviceOptions" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <OptionSelect v-else-if="editor === 'tariff'" :options="tariffOptions" :none="spec.none_label ? backendText(String(spec.none_label)) : undefined" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <TableEditor v-else-if="editor === 'table'" :fields="spec.items?.fields" :item-label="itemLabel" :model-value="modelValue" :self-id="selfId" @update:model-value="set" />
  <ListEditor v-else-if="editor === 'list'" :item="spec.items" :item-label="itemLabel" :model-value="modelValue" :self-id="selfId" @update:model-value="set" />
  <MapEditor v-else-if="editor === 'map'" :value-spec="spec.values" :key-spec="spec.keys ?? null" :item-label="itemLabel" :model-value="modelValue" @update:model-value="set" />
  <SchemaForm v-else-if="editor === 'object'" class="cfg-nested" :part="part" :specs="spec.fields" :model-value="modelValue" :self-id="selfId" @update:model-value="set" />
  <JsonEditor v-else-if="editor === 'json'" :kind="spec.kind" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <EntityValueInput v-else-if="editor === 'entity-value'" :spec="spec" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
  <EntityPicker v-else-if="editor === 'entity'" :model-value="modelValue" :domains="spec.domains ?? []"
                :units="spec.units ?? []" :unit-free-domains="spec.unit_free_domains ?? []" :aria-label="ariaLabel" @update:model-value="set" />
  <ScalarInput v-else :spec="spec" :model-value="modelValue" :aria-label="ariaLabel" @update:model-value="set" />
</template>
