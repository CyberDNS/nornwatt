<script setup lang="ts">
import type { ConfigDevice, ParamSpec, Specs } from '../api'
import type { Binding, Connection, DeviceFormModel } from './deviceFormModel'
import { computed, reactive, watch } from 'vue'
import FormShell from './FormShell.vue'
import HistoryImportSection from './HistoryImportSection.vue'
import { newDevice } from './deviceFormModel'
import { useConfig, useConfigForm, clone } from './useConfig'
import { useDevicePreset } from './useDevicePreset'
import { useDeviceTariffs } from './useDeviceTariffs'
import { useOnPowerHint } from './useOnPowerHint'

const CONNECTIONS: Record<Connection, { label: string, description: string }> = {
  metered_by:    { label: 'Behind meter', description: 'Its power is part of what this meter reads. Builds the metering tree used for tariffs and costs.' },
  controlled_by: { label: 'Controlled by', description: 'The switch that executes this device\'s plan.' },
  included_in:   { label: 'Included in', description: 'A consumer whose meter already contains this load.' },
}

// Form for one device.  Every part is a SchemaForm over specs from
// /api/config/schema: the plugin's settings, the binding of each capability,
// the category's params and its connections.  Its parts: the presets
// (useDevicePreset), the tariffs (useDeviceTariffs), the power a switch
// learns (useOnPowerHint) and the import of past data (HistoryImportSection).
const props = withDefaults(defineProps<{
  /** null = new device */
  device?: ConfigDevice | null
  /** The preselected category of a new device. */
  category?: string | null
}>(), { device: null, category: null })
const emit = defineEmits<{ done: [message: string], cancel: [] }>()

interface Capability { cap: string, required: boolean, provided: boolean, bindable: boolean }

const cfg = useConfig()
// The page only shows the form once the schema is there.
const schema = computed(() => cfg.schema.value!)
const isNew = props.device == null
const readOnly = !!props.device?.imported
const form = reactive<DeviceFormModel>((clone(props.device) as DeviceFormModel | null) ?? newDevice(props.category))
form.settings ??= {}
form.capabilities ??= {}
form.params ??= {}

const categorySchema = computed(() => schema.value.categories.find(c => c.category === form.category) ?? null)
// Old type names (legacy) are only listed for a device that already uses one.
const plugins = computed(() => schema.value.plugins.filter(p =>
  (!p.categories.length || p.categories.includes(form.category)) && (!p.legacy || p.type === form.type)))
const plugin = computed(() => schema.value.plugins.find(p => p.type === form.type) ?? null)

// A new device: take the only matching plugin, drop a plugin that does not fit.
watch(() => form.category, () => {
  if (isNew && !plugins.value.some(p => p.type === form.type)) {
    form.type = plugins.value.length === 1 ? plugins.value[0].type : ''
  }
}, { immediate: true })

// Observe mode (issue #134): a device Nornwatt commands starts in
// observe (plans, sends nothing); an entry without control: is active.
const controlled = computed(() => (schema.value.controlled_categories ?? []).includes(form.category))
watch(controlled, (yes) => {
  if (!yes) form.control = null
  else if (isNew && form.control == null) form.control = 'observe'
}, { immediate: true })
const controlSpec: ParamSpec = {
  kind: 'str', label: 'Control', default: 'active', choices: ['observe', 'active'],
  choice_labels: { observe: 'Observe only', active: 'Control it' },
  description: 'Observe only: Nornwatt plans this device and shows what it would do and save, '
    + 'but sends it nothing. Control it: Nornwatt sends the commands.',
}

const { presets, preset, chosenPreset, applyPreset } = useDevicePreset(form)

// Basics as specs, so they render like every other field.
const basics = computed<{ label: ParamSpec, color: ParamSpec }>(() => ({
  label:  { kind: 'str', label: 'Name', description: 'Shown in the UI and in Home Assistant' },
  // The device's colour (core/appearance): "Automatic" or a swatch.
  color:  { ...(schema.value.device_color ?? { kind: 'str', label: 'Colour', widget: 'swatch' }), automatic: true },
}))

const { isMeter, gridConnection, tariffSpecs, tariffValues, setTariffs, moreSpecs, moreValues, setMore } = useDeviceTariffs(form)

const capabilities = computed<Capability[]>(() => {
  const cs = categorySchema.value
  if (!cs) return []
  const provides = plugin.value?.provides ?? []
  const bindable = plugin.value?.bindable ?? []
  return [...cs.required_capabilities.map(c => [c, true] as const), ...cs.optional_capabilities.map(c => [c, false] as const)]
    .map(([cap, required]) => ({ cap, required, provided: provides.includes(cap), bindable: bindable.includes(cap) }))
    // Optional capabilities the plugin can neither provide nor bind are noise.
    .filter(c => c.required || c.provided || c.bindable || form.capabilities[c.cap])
})
// Nothing to configure when the plugin delivers everything by itself.
const allBuiltIn = computed(() => capabilities.value.length > 0
  && capabilities.value.every(c => c.provided && !form.capabilities[c.cap]))
// The binding's required key only counts when the capability must be bound.
function bindingSpecs(c: Capability): Specs {
  const specs = plugin.value?.bindings?.[c.cap] ?? plugin.value?.binding ?? {}
  return Object.fromEntries(Object.entries(specs).map(([k, spec]) =>
    [k, { ...spec, required: !!spec.required && c.required && !c.provided }]))
}
function setBinding(cap: string, value: Binding | undefined) {
  if (value === undefined) delete form.capabilities[cap]
  else form.capabilities[cap] = value
}

const connectionSpecs = computed<Specs>(() => Object.fromEntries(
  Object.entries(categorySchema.value?.connections ?? {}).map(([conn, cats]) =>
    [conn, { kind: 'str', ref: cats, ...CONNECTIONS[conn as Connection] }])))
const connections = computed(() => Object.keys(connectionSpecs.value) as Connection[])
const connectionValues = computed(() => Object.fromEntries(connections.value.map(k => [k, form[k] ?? undefined])))
function setConnections(v: Partial<Record<Connection, string>> | undefined) {
  for (const k of connections.value) form[k] = v?.[k] ?? null
}

const { powerBound, paramSpecs, onPowerHint } = useOnPowerHint(form, computed(() => categorySchema.value?.params ?? {}), !isNew)

const isBaseline = computed(() => form.type === 'baseline')
const learningKind = computed(() => schema.value.learning_kinds[form.category] ?? '')
const showForecast = computed(() => form.category === 'consumer' || form.forecast != null)
const showLearning = computed(() => !!learningKind.value || form.learning !== true)

const idProblem = computed(() => {
  if (!isNew || !form.id) return null
  if (!/^[a-z][a-z0-9_]*$/.test(form.id)) return 'Lower-case letters, digits and "_", starting with a letter.'
  if (cfg.devices.value.some(d => d.id === form.id)) return 'This id is already used.'
  return null
})
const ready = () => !readOnly && !!form.id && !!form.category && !!form.type && !idProblem.value

const state = useConfigForm({
  kind: 'devices', id: () => form.id, value: () => form, create: isNew, ready, watchSource: form,
})
if (!isNew && !readOnly) state.check()

async function save() {
  if (await state.save()) emit('done', `${form.label || form.id} ${isNew ? 'added' : 'saved'} and applied.`)
}
async function remove() {
  if (await state.remove()) emit('done', `${form.label || form.id} removed.`)
}
</script>

<template>
  <FormShell :title="isNew ? 'New device' : (form.label || form.id)" :form="state" :read-only="readOnly"
             :save-label="isNew ? 'Add device' : 'Save and apply'" :removable="!isNew && !readOnly"
             :remove-hint="'Remove ' + form.id + ' from config.yaml? Its history stays in the database.'"
             @save="save" @remove="remove" @cancel="$emit('cancel')">
    <template #note>
      <p v-if="readOnly" class="cfg-note">
        Imported from the Home Assistant Energy dashboard — not in config.yaml. Exclude it under
        System → Energy dashboard import, or add a device with the same sensor to replace it.
      </p>
    </template>

    <section v-if="isNew && presets.length" class="cfg-preset">
      <h3>Start from a preset</h3>
      <div class="cfg-grid">
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">Preset</span>
            <select v-model="preset.id">
              <option value="">— none, set up by hand</option>
              <option v-for="p in presets" :key="p.id" :value="p.id">{{ p.title }}{{ p.verified ? '' : ' (not yet checked)' }}</option>
            </select>
          </label>
          <div v-if="chosenPreset" class="cfg-hint">
            {{ chosenPreset.integration }} · <a :href="chosenPreset.url" target="_blank" rel="noopener">integration</a>
          </div>
        </div>
        <div v-for="(v, name) in chosenPreset?.variables ?? {}" :key="name" class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">{{ v.label }}</span>
            <input type="text" v-model.trim="preset.values[name]" :placeholder="v.example"
                   autocapitalize="off" spellcheck="false" />
          </label>
          <div class="cfg-hint">e.g. {{ v.example }}</div>
        </div>
      </div>
      <template v-if="chosenPreset">
        <p class="cfg-note">{{ chosenPreset.description }}</p>
        <button type="button" class="btn btn-neutral" @click="applyPreset">Fill in the form</button>
      </template>
    </section>

    <section>
      <h3>Device</h3>
      <div class="cfg-grid">
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">Kind of device<span class="cfg-req">*</span></span>
            <select v-model="form.category" :disabled="!isNew">
              <option value="" disabled>— choose</option>
              <option v-for="c in schema.categories" :key="c.category" :value="c.category">{{ c.title }}</option>
            </select>
          </label>
          <div class="cfg-hint">{{ categorySchema?.description }}<template v-if="categorySchema"> · </template><code class="cfg-key">category{{ form.category ? ': ' + form.category : '' }}</code></div>
        </div>
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">ID<span class="cfg-req">*</span></span>
            <input type="text" v-model.trim="form.id" :disabled="!isNew" placeholder="e.g. garage_charger"
                   autocapitalize="off" spellcheck="false" />
          </label>
          <div v-if="idProblem" class="ev-error">{{ idProblem }}</div>
          <div v-else class="cfg-hint">{{ isNew ? 'Key for stored data, MQTT and the API. Cannot be changed later.' : 'Cannot be changed: stored data is keyed by it.' }}</div>
        </div>
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">Connected through<span class="cfg-req">*</span></span>
            <select v-model="form.type" :disabled="!form.category">
              <option value="" disabled>— choose</option>
              <option v-for="p in plugins" :key="p.type" :value="p.type">{{ p.title }}</option>
              <option v-if="form.type && !plugins.some(p => p.type === form.type)" :value="form.type">{{ form.type }} (not for this kind of device)</option>
            </select>
          </label>
          <div class="cfg-hint">{{ plugin?.description || 'How Nornwatt talks to the device.' }} · <code class="cfg-key">type{{ form.type ? ': ' + form.type : '' }}</code></div>
        </div>
        <SchemaField name="label" :spec="basics.label" :model-value="form.label || undefined" @update:model-value="form.label = $event ?? ''" />
        <SchemaField name="color" :spec="basics.color" :self-id="form.id" :model-value="form.color || undefined" @update:model-value="form.color = $event ?? null" />
        <SchemaField v-if="controlled" name="control" :spec="controlSpec" :model-value="form.control || undefined" @update:model-value="form.control = $event ?? null" />
      </div>
    </section>

    <section v-if="plugin && (!plugin.settings || Object.keys(plugin.settings).length || Object.keys(form.settings).length)">
      <h3>{{ plugin.title }}</h3>
      <SchemaForm v-if="plugin.settings" :specs="plugin.settings" :model-value="form.settings" :self-id="form.id"
                  :key-prefix="form.type + ':'" extras @update:model-value="form.settings = $event ?? {}" />
      <JsonEditor v-else kind="dict" :model-value="form.settings" @update:model-value="form.settings = $event ?? {}" />
    </section>

    <section v-if="categorySchema && plugin && capabilities.length">
      <h3>What it provides</h3>
      <p v-if="allBuiltIn" class="cfg-hint">
        Built into {{ plugin.title }}, nothing to set up:
        {{ capabilities.map(c => cfg.capabilityTitle(c.cap)).join(', ') }}.
      </p>
      <div v-else class="cfg-caps">
        <div v-for="c in capabilities" :key="c.cap" class="cfg-cap">
          <div class="cfg-cap-name">
            {{ cfg.capabilityTitle(c.cap) }}<span v-if="c.required" class="cfg-req" title="required">*</span>
            <span v-if="c.provided" class="pill pill-ok" :title="'Delivered by ' + plugin.title + ' itself'">built in</span>
            <span v-else-if="!c.bindable" class="pill pill-off">not possible with {{ plugin.title }}</span>
            <code class="cfg-key">{{ c.cap }}</code>
          </div>
          <SchemaForm v-if="c.bindable" :specs="bindingSpecs(c)" :model-value="form.capabilities[c.cap]"
                      :key-prefix="c.cap + ':'" :show-keys="false" extras @update:model-value="setBinding(c.cap, $event)" />
        </div>
      </div>
    </section>

    <section v-if="categorySchema && Object.keys(categorySchema.params).length">
      <h3>Parameters</h3>
      <p v-if="form.category === 'meter'" class="cfg-hint">{{ gridConnection
        ? 'This meter is behind no other meter, so it is the grid connection.'
        : 'A sub-meter. The grid connection limit is set on the meter that is behind no other.' }}</p>
      <SchemaForm :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                  :context="{ metered_by: form.metered_by }"
                  :key-prefix="form.category + ':'" @update:model-value="form.params = $event ?? {}" />
      <p v-if="powerBound" class="cfg-hint" data-testid="on-power-hint">
        <b>Power while on:</b> {{ onPowerHint ?? 'learned from the power sensor once the switch has run a few times; this value is only the start.' }}
      </p>
    </section>

    <section v-if="Object.keys(connectionSpecs).length">
      <h3>Connections</h3>
      <SchemaForm :specs="connectionSpecs" :model-value="connectionValues" :self-id="form.id" @update:model-value="setConnections" />
    </section>

    <section v-if="isMeter">
      <h3>Tariffs</h3>
      <p class="cfg-hint">The devices behind this meter are billed on its tariffs.</p>
      <SchemaForm :specs="tariffSpecs" :model-value="tariffValues" :self-id="form.id" @update:model-value="setTariffs" />
    </section>

    <section v-if="showForecast || showLearning">
      <h3>Forecast and learning</h3>
      <div class="cfg-grid">
        <div v-if="showLearning" class="cfg-field cfg-wide">
          <div class="cfg-label" role="group" aria-label="learning">
            <span class="cfg-name">Learning</span>
            <LearningEditor :kind="learningKind" :model-value="form.learning" @update:model-value="form.learning = $event ?? true" />
          </div>
          <div class="cfg-hint">{{ learningKind === 'thermal_load'
            ? 'Learn how fast the temperature changes while running and while off; the configured rates are used until a model is fitted.'
            : isBaseline
              ? 'The baseline\'s forecast is always learned, from the history Nornwatt keeps of it. Only the temperature, weather, days and exclusion options apply here.'
              : 'Learn the consumption forecast from the device\'s power sensor in Home Assistant.' }}</div>
        </div>
        <div v-if="showForecast" class="cfg-field cfg-wide">
          <div class="cfg-label" role="group" aria-label="forecast">
            <span class="cfg-name">Forecast</span>
            <PluginEditor kind="forecast" scope="device" optional :model-value="form.forecast ?? undefined" @update:model-value="form.forecast = $event ?? null" />
          </div>
          <div class="cfg-hint">An explicit forecast for this consumer. With learning on, a static profile here is the fallback until a model is fitted.</div>
        </div>
      </div>
    </section>

    <HistoryImportSection v-model="form.history" :category="form.category" :capabilities="form.capabilities"
                          :stored-id="!isNew && device?.history ? device.id : null" :baseline="isBaseline" />

    <SchemaForm v-if="categorySchema" :specs="moreSpecs" :model-value="moreValues" :self-id="form.id"
                @update:model-value="setMore" />
  </FormShell>
</template>
