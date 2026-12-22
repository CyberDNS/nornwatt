<script setup lang="ts">
import type { ConfigDevice, ParamSpec, Specs } from '../api'
import type { Binding, Connection, DeviceFormModel } from './deviceFormModel'
import { computed, reactive, watch } from 'vue'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import FormShell from './FormShell.vue'
import HistoryImportSection from './HistoryImportSection.vue'
import { newDevice } from './deviceFormModel'
import { type Notice, notice } from './notice'
import { useConfig, useConfigForm, clone } from './useConfig'
import { useDevicePreset } from './useDevicePreset'
import { useDeviceTariffs } from './useDeviceTariffs'
import { useOnPowerHint } from './useOnPowerHint'

// The config.yaml key (and value) a field writes, shown as code.
function yamlKey(key: string, value?: string): string {
  return value ? `${key}: ${value}` : key
}

const CONNECTIONS: Record<Connection, () => { label: string, description: string }> = {
  metered_by:    () => ({ label: t('settings.device.connection.meteredBy'), description: t('settings.device.connection.meteredByHint') }),
  controlled_by: () => ({ label: t('settings.device.connection.controlledBy'), description: t('settings.device.connection.controlledByHint') }),
  included_in:   () => ({ label: t('settings.device.connection.includedIn'), description: t('settings.device.connection.includedInHint') }),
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
const emit = defineEmits<{ done: [message: Notice], cancel: [] }>()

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
const controlSpec = computed<ParamSpec>(() => ({
  kind: 'str', label: t('settings.device.control.label'), default: 'active', choices: ['observe', 'active'],
  choice_labels: { observe: t('settings.device.control.observe'), active: t('settings.device.control.active') },
  description: t('settings.device.control.hint'),
}))

const { presets, preset, chosenPreset, applyPreset } = useDevicePreset(form)

// Basics as specs, so they render like every other field.
const basics = computed<{ label: ParamSpec, color: ParamSpec }>(() => ({
  label:  { kind: 'str', label: t('settings.device.name'), description: t('settings.device.nameHint') },
  // The device's colour (core/appearance): "Automatic" or a swatch.
  color:  { ...(schema.value.device_color ?? { kind: 'str', label: t('settings.device.colour'), widget: 'swatch' }), automatic: true },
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
    [conn, { kind: 'str', ref: cats, ...CONNECTIONS[conn as Connection]() }])))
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
  if (!/^[a-z][a-z0-9_]*$/.test(form.id)) return t('settings.id.pattern')
  if (cfg.devices.value.some(d => d.id === form.id)) return t('settings.id.used')
  return null
})
const ready = () => !readOnly && !!form.id && !!form.category && !!form.type && !idProblem.value

const state = useConfigForm({
  kind: 'devices', id: () => form.id, value: () => form, create: isNew, ready, watchSource: form,
})
if (!isNew && !readOnly) state.check()

async function save() {
  if (!await state.save()) return
  const name = form.label || form.id
  emit('done', isNew
    ? notice(t('settings.notice.deviceAdded', { name }), t('settings.notice.deviceAddedSaved', { name }))
    : notice(t('settings.notice.deviceSaved', { name }), t('settings.notice.deviceSavedSaved', { name })))
}
async function remove() {
  if (await state.remove()) emit('done', notice(t('settings.notice.deviceRemoved', { name: form.label || form.id })))
}
</script>

<template>
  <FormShell :title="isNew ? $t('settings.device.new') : (form.label || form.id)" :form="state" :read-only="readOnly"
             :save-label="isNew ? $t('settings.device.add') : $t('settings.actions.saveAndApply')" :removable="!isNew && !readOnly"
             :remove-hint="$t('settings.device.removeHint', { id: form.id })"
             @save="save" @remove="remove" @cancel="$emit('cancel')">
    <template #note>
      <p v-if="readOnly" class="cfg-note">
        {{ $t('settings.device.imported') }}
      </p>
    </template>

    <section v-if="isNew && presets.length" class="cfg-preset">
      <h3>{{ $t('settings.device.preset.title') }}</h3>
      <div class="cfg-grid">
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">{{ $t('settings.device.preset.label') }}</span>
            <select v-model="preset.id">
              <option value="">{{ $t('settings.device.preset.none') }}</option>
              <option v-for="p in presets" :key="p.id" :value="p.id">{{ p.verified ? backendText(p.title) : $t('settings.device.preset.unverified', { title: backendText(p.title) }) }}</option>
            </select>
          </label>
          <div v-if="chosenPreset" class="cfg-hint">
            {{ chosenPreset.integration }} · <a :href="chosenPreset.url" target="_blank" rel="noopener">{{ $t('settings.device.preset.integration') }}</a>
          </div>
        </div>
        <div v-for="(v, name) in chosenPreset?.variables ?? {}" :key="name" class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">{{ backendText(v.label) }}</span>
            <input type="text" v-model.trim="preset.values[name]" :placeholder="v.example"
                   autocapitalize="off" spellcheck="false" />
          </label>
          <div class="cfg-hint">{{ $t('settings.device.preset.example', { example: v.example }) }}</div>
        </div>
      </div>
      <template v-if="chosenPreset">
        <p class="cfg-note">{{ backendText(chosenPreset.description) }}</p>
        <button type="button" class="btn btn-neutral" @click="applyPreset">{{ $t('settings.device.preset.apply') }}</button>
      </template>
    </section>

    <section>
      <h3>{{ $t('settings.device.section.device') }}</h3>
      <div class="cfg-grid">
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">{{ $t('settings.device.category') }}<span class="cfg-req">*</span></span>
            <select v-model="form.category" :disabled="!isNew">
              <option value="" disabled>{{ $t('settings.choose') }}</option>
              <option v-for="c in schema.categories" :key="c.category" :value="c.category">{{ backendText(c.title) }}</option>
            </select>
          </label>
          <div class="cfg-hint">{{ backendText(categorySchema?.description) }}<template v-if="categorySchema"> · </template><code class="cfg-key">{{ yamlKey('category', form.category) }}</code></div>
        </div>
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">{{ $t('settings.id.label') }}<span class="cfg-req">*</span></span>
            <input type="text" v-model.trim="form.id" :disabled="!isNew" :placeholder="$t('settings.device.idPlaceholder')"
                   autocapitalize="off" spellcheck="false" />
          </label>
          <div v-if="idProblem" class="ev-error">{{ idProblem }}</div>
          <div v-else class="cfg-hint">{{ isNew ? $t('settings.device.idHintNew') : $t('settings.device.idHint') }}</div>
        </div>
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">{{ $t('settings.device.type') }}<span class="cfg-req">*</span></span>
            <select v-model="form.type" :disabled="!form.category">
              <option value="" disabled>{{ $t('settings.choose') }}</option>
              <option v-for="p in plugins" :key="p.type" :value="p.type">{{ backendText(p.title) }}</option>
              <option v-if="form.type && !plugins.some(p => p.type === form.type)" :value="form.type">{{ $t('settings.device.typeMisfit', { type: form.type }) }}</option>
            </select>
          </label>
          <div class="cfg-hint">{{ plugin?.description ? backendText(plugin.description) : $t('settings.device.typeHint') }} · <code class="cfg-key">{{ yamlKey('type', form.type) }}</code></div>
        </div>
        <SchemaField name="label" :spec="basics.label" :model-value="form.label || undefined" @update:model-value="form.label = $event ?? ''" />
        <SchemaField name="color" :spec="basics.color" :self-id="form.id" :model-value="form.color || undefined" @update:model-value="form.color = $event ?? null" />
        <SchemaField v-if="controlled" name="control" :spec="controlSpec" :model-value="form.control || undefined" @update:model-value="form.control = $event ?? null" />
      </div>
    </section>

    <section v-if="plugin && (!plugin.settings || Object.keys(plugin.settings).length || Object.keys(form.settings).length)">
      <h3>{{ backendText(plugin.title) }}</h3>
      <SchemaForm v-if="plugin.settings" :specs="plugin.settings" :model-value="form.settings" :self-id="form.id"
                  :key-prefix="form.type + ':'" extras @update:model-value="form.settings = $event ?? {}" />
      <JsonEditor v-else kind="dict" :model-value="form.settings" @update:model-value="form.settings = $event ?? {}" />
    </section>

    <section v-if="categorySchema && plugin && capabilities.length">
      <h3>{{ $t('settings.device.provides.title') }}</h3>
      <p v-if="allBuiltIn" class="cfg-hint">
        {{ $t('settings.device.provides.allBuiltIn', { plugin: backendText(plugin.title), list: capabilities.map(c => backendText(cfg.capabilityTitle(c.cap))).join(', ') }) }}
      </p>
      <div v-else class="cfg-caps">
        <div v-for="c in capabilities" :key="c.cap" class="cfg-cap">
          <div class="cfg-cap-name">
            {{ backendText(cfg.capabilityTitle(c.cap)) }}<span v-if="c.required" class="cfg-req" :title="$t('settings.required')">*</span>
            <span v-if="c.provided" class="pill pill-ok" :title="$t('settings.device.provides.deliveredBy', { plugin: backendText(plugin.title) })">{{ $t('settings.device.provides.builtIn') }}</span>
            <span v-else-if="!c.bindable" class="pill pill-off">{{ $t('settings.device.provides.notPossible', { plugin: backendText(plugin.title) }) }}</span>
            <code class="cfg-key">{{ c.cap }}</code>
          </div>
          <SchemaForm v-if="c.bindable" :specs="bindingSpecs(c)" :model-value="form.capabilities[c.cap]"
                      :key-prefix="c.cap + ':'" :show-keys="false" extras @update:model-value="setBinding(c.cap, $event)" />
        </div>
      </div>
    </section>

    <section v-if="categorySchema && Object.keys(categorySchema.params).length">
      <h3>{{ $t('settings.device.section.parameters') }}</h3>
      <p v-if="form.category === 'meter'" class="cfg-hint">{{ gridConnection
        ? $t('settings.device.meter.grid')
        : $t('settings.device.meter.sub') }}</p>
      <SchemaForm :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                  :context="{ metered_by: form.metered_by }"
                  :key-prefix="form.category + ':'" @update:model-value="form.params = $event ?? {}" />
      <p v-if="powerBound" class="cfg-hint" data-testid="on-power-hint">
        <i18n-t keypath="settings.device.onPower.line" scope="global">
          <template #label><b>{{ $t('settings.device.onPower.label') }}</b></template>
          <template #hint>{{ onPowerHint ?? $t('settings.device.onPower.none') }}</template>
        </i18n-t>
      </p>
    </section>

    <section v-if="Object.keys(connectionSpecs).length">
      <h3>{{ $t('settings.device.section.connections') }}</h3>
      <SchemaForm :specs="connectionSpecs" :model-value="connectionValues" :self-id="form.id" @update:model-value="setConnections" />
    </section>

    <section v-if="isMeter">
      <h3>{{ $t('settings.device.section.tariffs') }}</h3>
      <p class="cfg-hint">{{ $t('settings.device.meter.tariffs') }}</p>
      <SchemaForm :specs="tariffSpecs" :model-value="tariffValues" :self-id="form.id" @update:model-value="setTariffs" />
    </section>

    <section v-if="showForecast || showLearning">
      <h3>{{ $t('settings.device.section.forecast') }}</h3>
      <div class="cfg-grid">
        <div v-if="showLearning" class="cfg-field cfg-wide">
          <div class="cfg-label" role="group" :aria-label="$t('settings.device.learning.group')">
            <span class="cfg-name">{{ $t('settings.device.learning.label') }}</span>
            <LearningEditor :kind="learningKind" :model-value="form.learning" @update:model-value="form.learning = $event ?? true" />
          </div>
          <div class="cfg-hint">{{ learningKind === 'thermal_load'
            ? $t('settings.device.learning.thermal')
            : isBaseline
              ? $t('settings.device.learning.baseline')
              : $t('settings.device.learning.consumer') }}</div>
        </div>
        <div v-if="showForecast" class="cfg-field cfg-wide">
          <div class="cfg-label" role="group" :aria-label="$t('settings.device.forecast.group')">
            <span class="cfg-name">{{ $t('settings.device.forecast.label') }}</span>
            <PluginEditor kind="forecast" scope="device" optional :model-value="form.forecast ?? undefined" @update:model-value="form.forecast = $event ?? null" />
          </div>
          <div class="cfg-hint">{{ $t('settings.device.forecast.hint') }}</div>
        </div>
      </div>
    </section>

    <HistoryImportSection v-model="form.history" :category="form.category" :capabilities="form.capabilities"
                          :stored-id="!isNew && device?.history ? device.id : null" :baseline="isBaseline" />

    <SchemaForm v-if="categorySchema" :specs="moreSpecs" :model-value="moreValues" :self-id="form.id"
                @update:model-value="setMore" />
  </FormShell>
</template>
