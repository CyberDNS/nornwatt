<script setup lang="ts">
import type { Specs } from '../api'
import type { Binding, HistorySources } from './deviceFormModel'
import { computed, ref } from 'vue'
import { useConfig } from './useConfig'
import { bindingForm } from './powerBinding'
import { backendText } from '../i18n/backend'
import { importState, useHistoryImport } from './useHistoryImport'

// "Past data from Home Assistant" of a device's form (core/history_import):
// per field the keys of a binding (power: one entity, or one per direction,
// with the same switch as the binding above), and the state of the import.
const props = defineProps<{
  category: string
  /** The device's capability bindings: its own entities are offered as the source. */
  capabilities: Record<string, Binding>
  /** The stored device's id (its import can be read); null for a new one. */
  storedId: string | null
  /** The household baseline: it has no sensor of its own. */
  baseline: boolean
}>()
/** The device's `history:`. */
const history = defineModel<HistorySources | null>({ required: true })

const { schema } = useConfig()
const historyFields = computed(() => {
  const fields = schema.value?.history_fields?.[props.category]
  return fields && props.category && Object.keys(fields).length ? fields : null
})
const asBinding = (v: Binding | string | undefined) => (typeof v === 'string' ? { entity: v } : (v ?? undefined))
function setHistoryField(key: string, value: Binding | undefined) {
  const next = { ...(history.value ?? {}) }
  if (value && Object.values(value).some(v => v)) next[key] = value
  else delete next[key]
  history.value = Object.keys(next).length ? next : null
}
// A device read from Home Assistant has its past there: nothing to ask, unless
// an older sensor knows more.
const fromHa = computed(() => !!(props.capabilities?.power_w?.entity || props.capabilities?.power_w?.import_entity))
/** Whose past data the server takes from their own sensors (core/history_import.own_history_source). */
const automatic = computed(() => fromHa.value && ['meter', 'pv', 'battery'].includes(props.category))
const asked = ref(false)
const showFields = computed(() => asked.value || history.value != null)
const twoWay = computed(() => (schema.value?.categories.find(c => c.category === props.category)?.two_way ?? []).includes('power_w'))
const specsOf = (key: string | number, specs: Specs) => bindingForm(specs, twoWay.value, asBinding(history.value?.[key]))

const { status: importStatus, busy: importBusy, run, remove } = useHistoryImport(props.storedId)
const state = computed(() => importState(importStatus.value?.state ?? ''))
</script>

<template>
  <section v-if="historyFields">
    <h3>{{ $t('settings.history.title') }}</h3>
    <p v-if="baseline && showFields" class="cfg-hint">
      <i18n-t keypath="settings.history.baselineHint" scope="global">
        <template #whole><b>{{ $t('settings.history.wholeConsumption') }}</b></template>
      </i18n-t>
    </p>
    <p v-else-if="showFields" class="cfg-hint">
      {{ $t('settings.history.hint') }}
    </p>
    <p v-else class="cfg-hint">
      <template v-if="automatic">{{ $t('settings.device.pastOwn') }}</template>
      <button type="button" class="cfg-entity-all" @click="asked = true">{{ fromHa ? $t('settings.device.olderSensor') : $t('settings.device.addPast') }}</button>
    </p>
    <div v-if="showFields" class="cfg-caps">
      <div v-for="(f, key) in historyFields" :key="key" class="cfg-cap">
        <div class="cfg-cap-name">{{ baseline && key === 'power' ? $t('settings.history.wholeBehindMeter') : backendText(f.label) }}</div>
        <SchemaForm :specs="specsOf(key, f.specs)" :model-value="asBinding(history?.[key])"
                    :key-prefix="'history-' + key + ':'" :show-keys="false"
                    @update:model-value="setHistoryField(key, $event)" />
      </div>
    </div>
    <div v-if="importStatus?.configured && storedId" class="cfg-import" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px">
      <span class="pill" :class="state?.pill">
        {{ state?.text ?? importStatus.state }}
      </span>
      <span class="cfg-hint">{{ backendText(importStatus.message) }}</span>
      <button type="button" class="btn" :disabled="importBusy" @click="run(storedId)">
        {{ importStatus.state === 'imported' ? $t('settings.history.checkAgain') : $t('settings.history.importNow') }}</button>
      <button v-if="importStatus.state === 'imported'" type="button" class="btn" :disabled="importBusy"
              @click="remove(storedId)">{{ $t('settings.history.remove') }}</button>
    </div>
  </section>
</template>
