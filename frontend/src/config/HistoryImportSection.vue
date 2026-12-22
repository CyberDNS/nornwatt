<script setup lang="ts">
import type { Binding, HistorySources } from './deviceFormModel'
import { computed } from 'vue'
import { clone, useConfig } from './useConfig'
import { backendText } from '../i18n/backend'
import { importState, useHistoryImport } from './useHistoryImport'

// "Past data from Home Assistant" of a device's form (core/history_import):
// per field the keys of a binding (power: one entity, or one per direction,
// with the same switch as the binding above), and the state of the import.
const props = defineProps<{
  category: string
  /** The device's capability bindings: its own entities are offered as the source. */
  capabilities: Record<string, Binding>
  /** The stored device's id while it has a `history:` (its import can be read); null otherwise. */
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
// The device's own Home Assistant entities, offered as the source.
const ownEntities = computed(() => {
  const out: HistorySources = {}
  const pw = props.capabilities?.power_w
  if (pw?.entity) out.power = { entity: pw.entity }
  else if (pw?.import_entity && pw?.export_entity) {
    out.power = { import_entity: pw.import_entity, export_entity: pw.export_entity }
  }
  const soc = props.capabilities?.soc_pct?.entity
  if (soc && historyFields.value?.soc) out.soc = { entity: soc }
  return Object.keys(out).length ? out : null
})

const { status: importStatus, busy: importBusy, run, remove } = useHistoryImport(props.storedId)
const state = computed(() => importState(importStatus.value?.state ?? ''))
</script>

<template>
  <section v-if="historyFields">
    <h3>{{ $t('settings.history.title') }}</h3>
    <p v-if="baseline" class="cfg-hint">
      <i18n-t keypath="settings.history.baselineHint" scope="global">
        <template #whole><b>{{ $t('settings.history.wholeConsumption') }}</b></template>
      </i18n-t>
    </p>
    <p v-else class="cfg-hint">
      {{ $t('settings.history.hint') }}
    </p>
    <p v-if="ownEntities && !history" class="cfg-hint">
      <button type="button" class="btn" @click="history = clone(ownEntities)">{{ $t('settings.history.useOwn') }}</button>
    </p>
    <div class="cfg-caps">
      <div v-for="(f, key) in historyFields" :key="key" class="cfg-cap">
        <div class="cfg-cap-name">{{ baseline && key === 'power' ? $t('settings.history.wholeBehindMeter') : backendText(f.label) }} <code class="cfg-key">{{ key }}</code></div>
        <SchemaForm :specs="f.specs" :model-value="asBinding(history?.[key])"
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
