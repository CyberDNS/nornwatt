<script>
import { defineComponent, computed, reactive, ref, watch, onMounted } from 'vue'
import FormShell from './FormShell.vue'
import { useConfig, useConfigForm, clone, resolveTariff } from './useConfig.js'
import { fetchHistoryImport, runHistoryImport, removeHistoryImport, fetchLearned } from '../api.js'
import { onPowerText } from '../lib/learned'

const CONNECTIONS = {
  metered_by:    { label: 'Behind meter', description: 'Its power is part of what this meter reads. Builds the metering tree used for tariffs and costs.' },
  controlled_by: { label: 'Controlled by', description: 'The switch that executes this device\'s plan.' },
  included_in:   { label: 'Included in', description: 'A consumer whose meter already contains this load.' },
}

// Form for one device.  Every part is a SchemaForm over specs from
// /api/config/schema: the plugin's settings, the binding of each capability,
// the category's params and its connections.
export default defineComponent({
  name: 'DeviceForm',
  components: { FormShell },
  props: {
    device:   { type: Object, default: null },    // null = new device
    category: { type: String, default: null },    // preselected category for a new device
  },
  emits: ['done', 'cancel'],

  setup(props, { emit }) {
    const cfg = useConfig()
    const schema = cfg.schema
    const isNew = props.device == null
    const readOnly = !!props.device?.imported
    const form = reactive(clone(props.device) ?? {
      id: '', category: props.category ?? '', type: '', label: '', color: null,
      import_tariff: null, export_tariff: null, default: false,
      settings: {}, capabilities: {}, params: {},
      metered_by: null, controlled_by: null, included_in: null,
      forecast: null, learning: true, history: null, ha_discovery: true, control: null,
    })
    for (const key of ['settings', 'capabilities', 'params']) form[key] ??= {}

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
    const controlSpec = {
      kind: 'str', label: 'Control', default: 'active', choices: ['observe', 'active'],
      choice_labels: { observe: 'Observe only', active: 'Control it' },
      description: 'Observe only: Nornwatt plans this device and shows what it would do and save, '
        + 'but sends it nothing. Control it: Nornwatt sends the commands.',
    }

    // Presets (core/presets.py): a ready-made device for a common integration.
    // Picking one asks for its variables (an entity prefix, …) and fills the
    // form; nothing is saved until the user saves the form.
    const presets = computed(() => (schema.value.presets ?? []).filter(p => p.category === form.category))
    const preset = reactive({ id: '', values: {} })
    const chosenPreset = computed(() => presets.value.find(p => p.id === preset.id) ?? null)
    watch(() => preset.id, () => {
      preset.values = Object.fromEntries(Object.entries(chosenPreset.value?.variables ?? {})
        .map(([name, v]) => [name, v.example ?? '']))
    })
    function fillVariables(value) {
      if (typeof value === 'string') {
        return value.replace(/\{([a-z_][a-z0-9_]*)\}/g, (m, name) => preset.values[name] ?? m)
      }
      if (Array.isArray(value)) return value.map(fillVariables)
      if (value && typeof value === 'object') {
        return Object.fromEntries(Object.entries(value).map(([k, v]) => [fillVariables(k), fillVariables(v)]))
      }
      return value
    }
    function applyPreset() {
      const p = chosenPreset.value
      if (!p) return
      const device = fillVariables(p.device)
      form.type = device.type
      form.settings = clone(device.settings ?? {})
      form.capabilities = clone(device.capabilities ?? {})
      form.params = { ...form.params, ...clone(device.params ?? {}) }
      if (!form.label) form.label = p.title.replace(/ \(.*\)$/, '')
    }

    // Basics as specs, so they render like every other field.
    const basics = computed(() => ({
      label:  { kind: 'str', label: 'Name', description: 'Shown in the UI and in Home Assistant' },
      // The device's colour (core/appearance): "Automatic" or a swatch.
      color:  { ...(schema.value.device_color ?? { kind: 'str', label: 'Colour', widget: 'swatch' }), automatic: true },
    }))

    // Tariffs (core/tariff_resolution.py): a meter names the tariffs of the
    // devices behind it; another device may override them.
    const isMeter = computed(() => form.category === 'meter')
    const inherited = (direction) => {
      // What it would be billed on without its own: its meter's, else the default meter's.
      const devices = (cfg.file.value?.devices ?? []).filter(d => d.id !== form.id)
      const self = { id: form.id || '\u0000new', category: form.category, metered_by: form.metered_by,
                     default: form.default }
      return resolveTariff([...devices, self], cfg.tariffEntries.value, self.id, direction)
    }
    const fromLabel = (direction) => {
      const t = inherited(direction)
      if (!t) return '— none'
      return isMeter.value ? `— from the meter it is behind (${t})` : `— from its meter (${t})`
    }
    const tariffSpecs = computed(() => isMeter.value
      ? {
          import_tariff: { kind: 'str', tariff: 'import', label: 'Purchase tariff', none_label: fromLabel('import'),
            description: 'What a kWh drawn from the grid costs for the devices behind this meter. '
              + 'Left empty: the tariff of the meter it is behind' },
          export_tariff: { kind: 'str', tariff: 'export', label: 'Feed-in tariff', none_label: fromLabel('export'),
            description: gridConnection.value
              ? 'What every kWh fed into the grid pays'
              : 'The plan and the savings use only the feed-in tariff of the grid connection for now; '
                + 'on a sub-meter it is checked and kept for later' },
          default: { kind: 'bool', label: 'Default meter', default: false,
            description: 'Devices behind no meter (e.g. chargers, loads without "Behind meter") are billed '
              + 'on the tariffs of this meter. Without a default meter: those of the grid connection' },
        }
      : {
          import_tariff: { kind: 'str', tariff: 'import', advanced: true, label: 'Purchase tariff (override)',
            none_label: fromLabel('import'),
            description: 'Only for special cases: bill this device on another purchase tariff than its meter\'s. '
              + 'Usually the meter it is behind sets the tariff (e.g. a difference meter for a heat pump)' },
          export_tariff: { kind: 'str', tariff: 'export', advanced: true, label: 'Feed-in tariff (override)',
            none_label: fromLabel('export'),
            description: 'Only for special cases, as the purchase tariff' },
        })
    const tariffValues = computed(() => ({
      import_tariff: form.import_tariff ?? undefined,
      export_tariff: form.export_tariff ?? undefined,
      ...(isMeter.value ? { default: form.default || undefined } : {}),
    }))
    function setTariffs(v) {
      form.import_tariff = v?.import_tariff ?? null
      form.export_tariff = v?.export_tariff ?? null
      form.default = isMeter.value && v?.default === true
    }
    // "More settings" at the end: Home Assistant, and on a device that is no
    // meter its tariff overrides.
    const moreSpecs = computed(() => (isMeter.value ? advancedSpecs : { ...tariffSpecs.value, ...advancedSpecs }))
    const moreValues = computed(() => ({ ...(isMeter.value ? {} : tariffValues.value),
                                         ha_discovery: form.ha_discovery === false ? false : undefined }))
    function setMore(v) {
      if (!isMeter.value) setTariffs(v)
      form.ha_discovery = v?.ha_discovery !== false
    }

    const capabilities = computed(() => {
      const cs = categorySchema.value
      if (!cs) return []
      const provides = plugin.value?.provides ?? []
      const bindable = plugin.value?.bindable ?? []
      return [...cs.required_capabilities.map(c => [c, true]), ...cs.optional_capabilities.map(c => [c, false])]
        .map(([cap, required]) => ({ cap, required, provided: provides.includes(cap), bindable: bindable.includes(cap) }))
        // Optional capabilities the plugin can neither provide nor bind are noise.
        .filter(c => c.required || c.provided || c.bindable || form.capabilities[c.cap])
    })
    // Nothing to configure when the plugin delivers everything by itself.
    const allBuiltIn = computed(() => capabilities.value.length > 0
      && capabilities.value.every(c => c.provided && !form.capabilities[c.cap]))
    // A meter that is behind no other meter is the grid connection.
    const gridConnection = computed(() => form.category === 'meter' && !form.metered_by)
    // The binding's required key only counts when the capability must be bound.
    function bindingSpecs(c) {
      const specs = plugin.value.bindings?.[c.cap] ?? plugin.value.binding
      return Object.fromEntries(Object.entries(specs).map(([k, spec]) =>
        [k, { ...spec, required: spec.required && c.required && !c.provided }]))
    }
    function setBinding(cap, value) {
      if (value === undefined) delete form.capabilities[cap]
      else form.capabilities[cap] = value
    }

    const connectionSpecs = computed(() => Object.fromEntries(
      Object.entries(categorySchema.value?.connections ?? {}).map(([conn, cats]) =>
        [conn, { kind: 'str', ref: cats, ...CONNECTIONS[conn] }])))
    const connectionValues = computed(() => Object.fromEntries(
      Object.keys(connectionSpecs.value).map(k => [k, form[k] ?? undefined])))
    function setConnections(v) {
      for (const k of Object.keys(connectionSpecs.value)) form[k] = v?.[k] ?? null
    }

    // Past data from Home Assistant (core/history_import): per field the
    // keys of a binding (power: one entity, or one per direction, with the
    // same switch as the binding above).
    const historyFields = computed(() => {
      const fields = schema.value.history_fields?.[form.category]
      return fields && form.category && Object.keys(fields).length ? fields : null
    })
    const asBinding = (v) => (typeof v === 'string' ? { entity: v } : (v ?? undefined))
    function setHistoryField(key, value) {
      const next = { ...(form.history ?? {}) }
      if (value && Object.values(value).some(v => v)) next[key] = value
      else delete next[key]
      form.history = Object.keys(next).length ? next : null
    }
    // The device's own Home Assistant entities, offered as the source.
    const ownEntities = computed(() => {
      const out = {}
      const pw = form.capabilities?.power_w
      if (pw?.entity) out.power = { entity: pw.entity }
      else if (pw?.import_entity && pw?.export_entity) {
        out.power = { import_entity: pw.import_entity, export_entity: pw.export_entity }
      }
      const soc = form.capabilities?.soc_pct?.entity
      if (soc && historyFields.value?.soc) out.soc = { entity: soc }
      return Object.keys(out).length ? out : null
    })
    const importStatus = ref(null)
    const importBusy = ref(false)
    async function loadImport() {
      if (isNew || !props.device?.history) return
      try { importStatus.value = await fetchHistoryImport(props.device.id) } catch { importStatus.value = null }
    }
    async function importAction(fn) {
      importBusy.value = true
      try { importStatus.value = await fn(props.device.id) } catch (e) {
        importStatus.value = { ...(importStatus.value ?? {}), state: 'error', message: String(e) }
      } finally { importBusy.value = false }
    }
    onMounted(loadImport)

    // A switch with a power sensor learns its power while on
    // (plugins/learned/on_power): its configured value is optional then.
    const powerBound = computed(() => {
      const b = form.category === 'switch' ? form.capabilities?.power_w : null
      return !!(b && (b.entity || b.import_entity))
    })
    const paramSpecs = computed(() => {
      const p = categorySchema.value?.params ?? {}
      if (!powerBound.value || !p.rated_power_w) return p
      return { ...p, rated_power_w: { ...p.rated_power_w, label: `${p.rated_power_w.label}, optional` } }
    })
    const onPower = ref(null)
    async function loadOnPower() {
      if (isNew || form.category !== 'switch') return
      try {
        onPower.value = (await fetchLearned({ summary: true }))
          .find(i => i.kind === 'on_power' && i.switch_id === form.id) ?? null
      } catch { /* the hint says nothing is learned */ }
    }
    onMounted(loadOnPower)
    const onPowerHint = computed(() => (onPower.value ? onPowerText(onPower.value).hint : null))

    const isBaseline = computed(() => form.type === 'baseline')
    const learningKind = computed(() => schema.value.learning_kinds[form.category] ?? '')
    const showForecast = computed(() => form.category === 'consumer' || form.forecast != null)
    const showLearning = computed(() => !!learningKind.value || form.learning !== true)
    const advancedSpecs = { ha_discovery: { kind: 'bool', default: true, advanced: true, label: 'Show in Home Assistant',
      description: 'Publish this device\'s readings to Home Assistant over MQTT' } }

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

    return { presets, preset, chosenPreset, applyPreset,
             powerBound, paramSpecs, onPower, onPowerHint,
             cfg, schema, isNew, readOnly, form, categorySchema, plugins, plugin, basics, capabilities,
             allBuiltIn, gridConnection, isMeter, tariffSpecs, tariffValues, setTariffs, moreSpecs, moreValues, setMore,
             bindingSpecs, setBinding, connectionSpecs, connectionValues, setConnections,
             controlled, controlSpec,
             isBaseline, learningKind, showForecast, showLearning, advancedSpecs, idProblem, state, save, remove,
             historyFields, asBinding, setHistoryField, ownEntities, importStatus, importBusy, importAction,
             runHistoryImport, removeHistoryImport }
  },
})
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

    <section v-if="historyFields">
      <h3>Past data from Home Assistant</h3>
      <p v-if="isBaseline" class="cfg-hint">
        Optional, for learning and charts. The baseline has no sensor of its own: name the sensor of the
        <b>whole consumption</b> behind the household meter. Nornwatt takes off, hour by hour, what the devices with
        their own meter consumed, and imports what is left (up to 2 years back). The result is first compared with
        the baseline Nornwatt calculates itself: a sensor that does not fit is refused.
      </p>
      <p v-else class="cfg-hint">
        Optional, for learning and charts. Imports this device's hourly history from Home Assistant once
        (up to 2 years back), so learning starts with data instead of from zero. Nornwatt keeps measuring
        the device as before; this is only about the time before. The entities are first compared with
        what Nornwatt measures itself: a wrong entity is refused, an inverted sign is corrected.
      </p>
      <p v-if="ownEntities && !form.history" class="cfg-hint">
        <button type="button" class="btn" @click="form.history = JSON.parse(JSON.stringify(ownEntities))">Use this device's entities</button>
      </p>
      <div class="cfg-caps">
        <div v-for="(f, key) in historyFields" :key="key" class="cfg-cap">
          <div class="cfg-cap-name">{{ isBaseline && key === 'power' ? 'Whole consumption behind the meter' : f.label }} <code class="cfg-key">{{ key }}</code></div>
          <SchemaForm :specs="f.specs" :model-value="asBinding(form.history?.[key])"
                      :key-prefix="'history-' + key + ':'" :show-keys="false"
                      @update:model-value="setHistoryField(key, $event)" />
        </div>
      </div>
      <div v-if="importStatus?.configured" class="cfg-import" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px">
        <span class="pill" :class="{ 'pill-ok': importStatus.state === 'imported',
                                     'pill-warn': ['waiting', 'pending'].includes(importStatus.state),
                                     'pill-off': ['refused', 'error', 'removed', 'nothing'].includes(importStatus.state) }">
          {{ { imported: 'Imported', waiting: 'Waiting', pending: 'Pending', refused: 'Not imported',
               removed: 'Removed', nothing: 'Nothing to import', error: 'Error' }[importStatus.state] ?? importStatus.state }}
        </span>
        <span class="cfg-hint">{{ importStatus.message }}</span>
        <button type="button" class="btn" :disabled="importBusy" @click="importAction(runHistoryImport)">
          {{ importStatus.state === 'imported' ? 'Check again' : 'Import now' }}</button>
        <button v-if="importStatus.state === 'imported'" type="button" class="btn" :disabled="importBusy"
                @click="importAction(removeHistoryImport)">Remove imported data</button>
      </div>
    </section>

    <SchemaForm v-if="categorySchema" :specs="moreSpecs" :model-value="moreValues" :self-id="form.id"
                @update:model-value="setMore" />
  </FormShell>
</template>
