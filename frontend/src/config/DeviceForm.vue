<script setup lang="ts">
import type { ConfigDevice, ParamSpec, Specs } from '../api'
import type { Binding, Connection, DeviceFormModel } from './deviceFormModel'
import { computed, onMounted, provide, reactive, ref, watch } from 'vue'
import { fetchIdChanges, type IdQuestion } from '../api'
import { t, te } from '../i18n'
import { backendText } from '../i18n/backend'
import ChangeDeviceId from './ChangeDeviceId.vue'
import ConnectionCard from './ConnectionCard.vue'
import IdChangeQuestion from './IdChangeQuestion.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import DeviceSection from './DeviceSection.vue'
import { injectStatus } from '../composables/useStatus'
import { factBadges, nowRow, withFacts } from '../lib/deviceNow'
import { KIND_ICONS, purposeOf } from '../lib/purposes'
import FormShell from './FormShell.vue'
import HistoryImportSection from './HistoryImportSection.vue'
import PowerCheck from './PowerCheck.vue'
import { maxCurrent } from './chargerCurrent'
import { connectionOf } from './connectionNeeds'
import { suggestId } from './deviceId'
import { expertSet, groupSummary, mainSummary } from './deviceSummary'
import { newDevice } from './deviceFormModel'
import { inPart } from './fields/part'
import { USED_ENTITIES } from './fields/scope'
import { applies, holds } from './fields/when'
import { levelOf, levelValue } from './tradeLevels'
import { bindingForm } from './powerBinding'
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

// The page of one device: a card per topic with what is set in a line, its
// fields on request, and the expert settings of all of them in a card at the
// end.  A new device first asks what it is and how it is connected, then only
// for what is needed.  Every part is a SchemaForm over specs from
// /api/config/schema: the plugin's settings, the binding of each capability,
// the category's params and its connections.  Its parts: the presets
// (useDevicePreset), the tariffs (useDeviceTariffs), the power a switch
// learns (useOnPowerHint) and the import of past data (HistoryImportSection).
const props = withDefaults(defineProps<{
  /** null = new device */
  device?: ConfigDevice | null
  /** The preselected category of a new device. */
  category?: string | null
  /** The card to open first. */
  section?: string | null
  /** The open id-change question of this device, when the list already
   *  asked (null: none); undefined: the form asks itself. */
  idQuestion?: IdQuestion | null
}>(), { device: null, category: null, section: null, idQuestion: undefined })
const emit = defineEmits<{ done: [message: Notice], cancel: [], notice: [message: Notice | null] }>()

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

/** A new device starts with what its kind suggests (ParamSpec.initial). */
function initialParams(category: string): Record<string, unknown> {
  const specs = schema.value.categories.find(c => c.category === category)?.params ?? {}
  const out = Object.fromEntries(Object.entries(specs).filter(([, s]) => s.initial !== undefined).map(([k, s]) => [k, s.initial]))
  // Unset it would mean no minimum until the wear is known.
  if (specs.trade_margin_per_kwh) out.trade_margin_per_kwh = levelValue('balanced', Number(schema.value.money_scale ?? 1))
  return out
}
function chooseCategory(category: string) {
  form.category = category
  form.params = initialParams(category)
  form.settings = {}
  form.capabilities = {}
}
if (isNew && form.category) form.params = initialParams(form.category)

// The ID follows the name until it is typed itself.
const idTyped = ref(false)
watch(() => form.label, (name) => {
  if (isNew && !idTyped.value) form.id = suggestId(name, cfg.devices.value.map(d => d.id))
})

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
// The binding's required key only counts when the capability must be bound.
function bindingSpecs(c: Capability): Specs {
  const specs = plugin.value?.bindings?.[c.cap] ?? plugin.value?.binding ?? {}
  return bindingForm(Object.fromEntries(Object.entries(specs).map(([k, spec]) =>
    [k, { ...spec, required: !!spec.required && c.required && !c.provided }])), twoWay(c.cap), form.capabilities[c.cap])
}
const twoWay = (cap: string) => (categorySchema.value?.two_way ?? []).includes(cap)
const isPower = (cap: string) => cap === 'power_w' || cap === 'battery_power_w'
const readings = computed(() => capabilities.value.filter(c => c.bindable && c.cap !== 'power_setpoint'))
const controlCaps = computed(() => capabilities.value.filter(c => c.bindable && c.cap === 'power_setpoint'))
// A value read from one entity (or one per phase) is a field like any other;
// power in two directions needs its own row.
function sensorField(c: Capability): { key: string, spec: ParamSpec } | null {
  const main = Object.entries(bindingSpecs(c)).filter(([, s]) => !s.advanced && !s.hidden)
  if (main.length !== 1) return null
  const [key, spec] = main[0]
  const hint = `settings.sensor.${c.cap}`
  return { key, spec: { ...spec, label: cfg.capabilityTitle(c.cap), description: te(hint) ? t(hint) : spec.description, required: c.required && !c.provided } }
}
const sensors = computed(() => readings.value.map(c => ({ ...c, field: sensorField(c) })))
const requiredSensors = computed(() => sensors.value.filter(s => s.required))
const optional = computed(() => sensors.value.filter(s => !s.required))
function setSensor(cap: string, key: string, value: unknown) {
  setBinding(cap, holds(value) ? { ...form.capabilities[cap], [key]: value } : undefined)
}
// How a bound value is read or commanded in detail: expert settings.
const details = computed(() => capabilities.value.filter(c => c.bindable && form.capabilities[c.cap]
  && Object.values(bindingSpecs(c)).some(s => s.advanced && !s.hidden)))
// Every entity the form reads: others of the same Home Assistant device are offered first.
provide(USED_ENTITIES, computed(() => Object.values(form.capabilities)
  .flatMap(b => [b?.entity, b?.import_entity, b?.export_entity]).filter((e): e is string => typeof e === 'string')))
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

const pick = (specs: Specs, keys: string[]): Specs => Object.fromEntries(Object.entries(specs).filter(([k]) => keys.includes(k)))
// Settings that only matter with an openWB: the cars' numbers there.
const hasOpenwb = computed(() => (cfg.file.value?.devices ?? []).some(d => d.type?.startsWith('openwb')))
const switchSpecs = computed(() => (controlled.value ? pick(connectionSpecs.value, ['controlled_by']) : {}))
const linkSpecs = computed(() => pick(connectionSpecs.value, controlled.value ? ['metered_by', 'included_in'] : ['metered_by', 'included_in', 'controlled_by']))
// Each card edits some of the connections: the others keep their value.
function setLinks(specs: Specs, v: Partial<Record<Connection, string>> | undefined) {
  setConnections({ ...connectionValues.value, ...Object.fromEntries(Object.keys(specs).map(k => [k, v?.[k as Connection]])) } as Partial<Record<Connection, string>>)
}

const { powerBound, paramSpecs, onPowerHint } = useOnPowerHint(form, computed(() => Object.fromEntries(
  Object.entries(categorySchema.value?.params ?? {}).filter(([k]) => hasOpenwb.value || !['charger_ids', 'push_soc_to_charger'].includes(k) || holds(form.params[k])))), !isNew)

// A charger's power is entered in kW: the current it is told follows.
watch(() => [form.params.max_power_kw, form.settings.phases, form.settings.voltage_v], () => {
  if (form.category !== 'charger') return
  const control = form.capabilities.power_setpoint
  const target = plugin.value?.settings?.max_current_a ? form.settings : control?.control === 'current' ? control : null
  if (!target) return
  const a = maxCurrent(form.params, form.settings)
  if (a === undefined) delete target.max_current_a
  else target.max_current_a = a
})

const isBaseline = computed(() => form.type === 'baseline')
const learningKind = computed(() => schema.value.learning_kinds[form.category] ?? '')
const showForecast = computed(() => form.category === 'consumer' || form.forecast != null)
// A plain sensor uses no electricity: nothing to learn, no tariff.
const learns = computed(() => showLearning.value || showForecast.value || hasGroup('learning'))
const isSensor = computed(() => form.category === 'sensor')
const showLearning = computed(() => !!learningKind.value || form.learning !== true)

const idProblem = computed(() => {
  if (!isNew || !form.id) return null
  if (!/^[a-z][a-z0-9_]*$/.test(form.id)) return t('settings.id.pattern')
  if (cfg.devices.value.some(d => d.id === form.id)) return t('settings.id.used')
  return null
})
// What a new device still needs, by name: said next to the button instead of
// as errors while it is being filled in.
const needed = computed<string[]>(() => {
  if (!isNew) return []
  const of = (specs: Specs | undefined, values: Record<string, unknown>, context: Record<string, unknown> = {}) =>
    Object.entries(specs ?? {}).filter(([k, s]) => s.required && !s.hidden && !holds(values[k]) && applies(s, { ...context, ...values }, specs!))
      .map(([k, s]) => backendText(s.label ?? k).replace(/ \([^()]*\)$/, ''))
  return [
    ...(form.label ? [] : [t('settings.device.name')]),
    ...(form.type ? [] : [t('settings.device.type')]),
    ...of(plugin.value?.settings, form.settings),
    ...capabilities.value.filter(c => c.required && c.bindable && !c.provided && !holds(form.capabilities[c.cap])).map(c => backendText(cfg.capabilityTitle(c.cap))),
    ...of(paramSpecs.value, form.params, { metered_by: form.metered_by }),
  ]
})
const ready = () => !readOnly && !needed.value.length && !!form.id && !!form.category && !!form.type && !idProblem.value
const original = JSON.stringify(form)
const dirty = computed(() => isNew || JSON.stringify(form) !== original)

const state = useConfigForm({
  kind: 'devices', id: () => form.id, value: () => form, create: isNew, ready, watchSource: form,
})
if (!isNew && !readOnly) state.check()

// ── what the closed cards say ──
const labelOf = (id: string) => cfg.devices.value.find(d => d.id === id)?.label ?? id
const summaries = computed(() => {
  const p = form.params
  return {
    main: mainSummary(form.category, paramSpecs.value, p, labelOf),
    connection: [plugin.value && backendText(plugin.value.title), form.settings.host,
      form.metered_by && t('settings.summary.behind', { name: labelOf(form.metered_by) })].filter(Boolean).join(' · '),
    sensors: capabilities.value.filter(c => c.cap !== 'power_setpoint' && form.capabilities[c.cap]).map(c => backendText(cfg.capabilityTitle(c.cap))).join(' · '),
    trips: groupSummary(paramSpecs.value, { use_learned_habits: true, ...p }, 'trips'),
    control: [!controlled.value ? null : form.control === 'observe' ? t('settings.summary.observed') : t('settings.summary.controlled'),
      form.controlled_by && labelOf(form.controlled_by), groupSummary(paramSpecs.value, p, 'control')].filter(Boolean).join(' · '),
    costs: isMeter.value
      ? [form.import_tariff, form.export_tariff].filter(Boolean).join(' · ') || t('settings.summary.standardTariff')
      : [groupSummary(paramSpecs.value, { ...p, trade_margin_per_kwh: undefined }, 'costs'), paramSpecs.value.trade_margin_per_kwh
        && t(`settings.trade.${levelOf(p.trade_margin_per_kwh, p.purchase_price != null && p.cycle_life != null, Number(schema.value.money_scale ?? 1))}`)]
        .filter(Boolean).join(' · '),
    learning: [p.efficiency === 'learned' && t('settings.summary.learnedEfficiency'), p.power_curve === 'learned' && t('settings.summary.learnedCurve'),
      hasGroup('learning') && p.efficiency !== 'learned' && p.power_curve !== 'learned' && t('settings.summary.entered'),
      form.learning === false ? t('settings.learning.off') : showLearning.value && t('settings.learning.on'),
      (form.history || (['meter', 'pv', 'battery'].includes(form.category) && (form.capabilities.power_w?.entity || form.capabilities.power_w?.import_entity)))
        && t('settings.summary.pastData')].filter(Boolean).join(' · '),
  }
})
const hasMain = computed(() => Object.values(paramSpecs.value).some(s => !s.group && !s.advanced && !s.hidden && (form.category !== 'meter' || gridConnection.value)))
const inGroup = (specs: Specs | undefined, group: string) => Object.values(specs ?? {}).some(s => (s.group ?? '') === group && !s.advanced && !s.hidden)
const hasGroup = (group: string) => inGroup(paramSpecs.value, group)
const pluginHas = (group: string) => inGroup(plugin.value?.settings, group)
const mainTitle = computed(() => t(`settings.device.section.main.${form.category}`))
const expertIn = (specs: Specs | undefined) => Object.values(specs ?? {}).some(s => !s.hidden && !s.legacy && inPart(s, 'expert'))
const expertCount = computed(() => expertSet(paramSpecs.value, form.params) + expertSet(plugin.value?.settings, form.settings)
  + expertSet(moreSpecs.value, moreValues.value)
  + details.value.reduce((n, c) => n + expertSet(bindingSpecs(c), form.capabilities[c.cap]), 0))
// What must be filled in is open on a new device; the rest has good defaults.
const open = reactive({ basics: isNew, main: isNew, connection: isNew, sensors: isNew, trips: false, control: false, costs: false, learning: false, expert: false })
if (props.section && props.section in open) open[props.section as keyof typeof open] = true

// ── the device right now ──
const live = injectStatus()
const nowOf = computed(() => {
  const d = isNew ? null : live.value?.devices?.find(v => v.device_id === form.id)
  if (!d) return null
  const row = nowRow(d, purposeOf(d))
  return withFacts(d.category === 'vehicle' ? { ...row, kind: 'car', socPct: d.soc_pct ?? null } : row, factBadges(d, { labelOf }))
})

// ── a connection the device needs and nobody has set up ──
const missing = computed(() => {
  const name = connectionOf(form.type, form.settings)
  const file = cfg.file.value
  if (!name || !file || file.sections.backends?.[name] || (name === 'homeassistant' && file.configuration?.homeassistant)) return null
  const spec = schema.value.sections.find(s => s.name === 'backends')?.fields[name]
  return spec ? { name, spec } : null
})

async function save() {
  if (!await state.save()) return
  const name = form.label || form.id
  emit('done', isNew
    ? notice(t('settings.notice.deviceAdded', { name }), t('settings.notice.deviceAddedSaved', { name }))
    : notice(t('settings.notice.deviceSaved', { name }), t('settings.notice.deviceSavedSaved', { name })))
}
// ── an id changed outside the UI: is this the device that vanished? ──
// Known before the form shows when it is opened from the list, so the card
// does not push the page down under the pointer a moment later.
const idQuestion = ref<IdQuestion | null>(props.idQuestion ?? null)
onMounted(async () => {
  if (isNew || props.idQuestion !== undefined) return
  try { idQuestion.value = (await fetchIdChanges()).questions.find(q => q.device_id === form.id) ?? null } catch { idQuestion.value = null }
})
function idAnswered(moved: boolean, oldId: string | null) {
  const name = form.label || form.id
  const old = cfg.devices.value.find(d => d.id === oldId)?.label ?? oldId ?? ''
  emit('done', notice(moved ? t('settings.notice.dataMoved', { name, old }) : t('settings.notice.newDevice', { name })))
}
function idChanged(newId: string) {
  emit('done', notice(t('settings.notice.idChanged', { name: form.label || newId, id: newId })))
}

async function remove() {
  if (await state.remove()) emit('done', notice(t('settings.notice.deviceRemoved', { name: form.label || form.id })))
}
</script>

<template>
  <div v-if="isNew && !form.category" class="panel cfg-form" data-testid="choose-kind">
    <div class="cfg-form-head">
      <h2>{{ $t('settings.device.kindTitle') }}</h2>
      <button type="button" class="btn btn-neutral" @click="$emit('cancel')">{{ $t('settings.actions.cancel') }}</button>
    </div>
    <div class="cfg-options cfg-kinds">
      <button v-for="c in schema.categories" :key="c.category" type="button" class="cfg-option cfg-kind" :data-kind="c.category" @click="chooseCategory(c.category)">
        <component :is="KIND_ICONS[c.category]" class="size-5" aria-hidden="true" />
        <span class="cfg-option-name">{{ backendText(c.title) }}</span>
        <span class="cfg-hint">{{ backendText(c.description) }}</span>
      </button>
    </div>
  </div>

  <template v-else>
    <template v-if="missing">
      <p class="cfg-conn-missing">{{ $t('settings.device.connectionNeeded', { name: form.label || backendText(plugin?.title) }) }}</p>
      <ConnectionCard :name="missing.name" :spec="missing.spec" :title="$t(`settings.connections.${missing.name}.title`)"
                      :hint="$t(`settings.connections.${missing.name}.hint`)" :needed-by="[form.label || form.id || backendText(plugin?.title)]" @notice="$emit('notice', $event)" />
    </template>

    <FormShell class="cfg-cards" :title="isNew ? $t('settings.device.new') : (form.label || form.id)" :form="state" :read-only="readOnly" :dirty="dirty"
               :missing="needed.length ? $t('settings.device.needed', { list: needed.join(', ') }) : ''"
               :save-label="isNew ? $t('settings.device.add') : $t('settings.actions.saveAndApply')" :removable="!isNew && !readOnly"
               :remove-hint="$t('settings.device.removeHint', { id: form.id })"
               @save="save" @remove="remove" @cancel="$emit('cancel')">
      <template #note>
        <p v-if="readOnly" class="cfg-note">
          {{ $t('settings.device.imported') }} <RouterLink class="section-link" to="/settings/energy-dashboard">{{ $t('settings.dashboard.choose') }}</RouterLink>
        </p>
        <p v-if="isNew" class="cfg-note">
          {{ backendText(categorySchema?.title) }} · <button type="button" class="cfg-entity-all" @click="chooseCategory('')">{{ $t('settings.device.changeKind') }}</button>
        </p>
        <IdChangeQuestion v-if="idQuestion" :question="idQuestion" @answered="idAnswered" @later="idQuestion = null" />
        <div v-if="nowOf" class="panel cfg-live-row"><DeviceNow :row="nowOf" /></div>
      </template>

      <DeviceSection name="basics" :title="$t('settings.device.section.basics')" :summary="form.label || form.id" v-model:open="open.basics">
        <div class="cfg-grid">
          <SchemaField name="label" :show-key="false" :spec="{ ...basics.label, required: isNew }" :model-value="form.label || undefined" @update:model-value="form.label = $event ?? ''" />
          <SchemaField name="color" :show-key="false" :spec="basics.color" :self-id="form.id" :model-value="form.color || undefined" @update:model-value="form.color = $event ?? null" />
        </div>
      </DeviceSection>

      <DeviceSection name="connection" :title="$t('settings.device.section.connection')" :summary="summaries.connection" v-model:open="open.connection">
        <div v-if="isNew && presets.length" class="cfg-preset">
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
        </div>

        <div class="cfg-grid cfg-flat">
          <div class="cfg-field">
            <label class="cfg-label"><span class="cfg-name">{{ $t('settings.device.type') }}<span class="cfg-req">*</span></span>
              <select v-model="form.type">
                <option value="" disabled>{{ $t('settings.choose') }}</option>
                <option v-for="p in plugins" :key="p.type" :value="p.type">{{ backendText(p.title) }}</option>
                <option v-if="form.type && !plugins.some(p => p.type === form.type)" :value="form.type">{{ $t('settings.device.typeMisfit', { type: form.type }) }}</option>
              </select>
            </label>
            <div class="cfg-hint">{{ plugin?.description ? backendText(plugin.description) : $t('settings.device.typeHint') }}</div>
          </div>
        <SchemaForm v-if="plugin?.settings && pluginHas('')" part="main" group="" :specs="plugin.settings" :model-value="form.settings" :self-id="form.id"
                    :key-prefix="form.type + ':'" @update:model-value="form.settings = $event ?? {}" />
        <SchemaForm v-if="Object.keys(linkSpecs).length" :specs="linkSpecs" :model-value="connectionValues" :self-id="form.id" @update:model-value="setLinks(linkSpecs, $event)" />
        <SchemaForm v-if="hasGroup('connection')" part="main" group="connection" :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                    @update:model-value="form.params = $event ?? {}" />
        </div>
        <p v-if="isMeter" class="cfg-hint">{{ gridConnection ? $t('settings.device.meter.grid') : $t('settings.device.meter.sub') }}</p>
      </DeviceSection>

      <DeviceSection v-if="sensors.length" name="sensors" :title="$t('settings.device.section.sensors')" :summary="summaries.sensors" v-model:open="open.sensors">
        <template v-for="(list, i) in [requiredSensors, optional]" :key="i">
          <div v-if="list.length" class="cfg-sensors">
            <h4 v-if="i">{{ $t('settings.device.optional') }}</h4>
            <div class="cfg-grid cfg-flat">
              <div v-for="s in list" :key="s.cap" :class="{ 'cfg-wide': !s.field }" :data-cap="s.cap">
                <SchemaField v-if="s.field" :name="s.cap" :show-key="false" :spec="s.field.spec" :model-value="form.capabilities[s.cap]?.[s.field.key]"
                             @update:model-value="setSensor(s.cap, s.field.key, $event)" />
                <template v-else>
                  <div class="cfg-cap-name">{{ backendText(cfg.capabilityTitle(s.cap)) }}<span v-if="s.required" class="cfg-req" :title="$t('settings.required')">*</span></div>
                  <p v-if="te(`settings.sensor.${s.cap}`)" class="cfg-hint">{{ $t(`settings.sensor.${s.cap}`) }}</p>
                  <SchemaForm part="main" :specs="bindingSpecs(s)" :model-value="form.capabilities[s.cap]"
                              :key-prefix="s.cap + ':'" :show-keys="false" @update:model-value="setBinding(s.cap, $event)" />
                </template>
                <PowerCheck v-if="isPower(s.cap)" :category="form.category" :two-way="twoWay(s.cap)" :binding="form.capabilities[s.cap]" @update:binding="setBinding(s.cap, $event)" />
              </div>
            <template v-if="i">
              <SchemaForm v-if="plugin?.settings && pluginHas('sensors')" part="main" group="sensors" :specs="plugin.settings" :model-value="form.settings" :self-id="form.id"
                          @update:model-value="form.settings = $event ?? {}" />
              <SchemaForm v-if="hasGroup('sensors')" part="main" group="sensors" :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                          @update:model-value="form.params = $event ?? {}" />
            </template>
            </div>
          </div>
        </template>
      </DeviceSection>

      <DeviceSection v-if="hasMain" name="main" :title="mainTitle" :summary="summaries.main" v-model:open="open.main">
        <div class="cfg-grid cfg-flat">
        <SchemaForm part="main" group="" :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                    :context="{ metered_by: form.metered_by }"
                    :key-prefix="form.category + ':'" @update:model-value="form.params = $event ?? {}" />
        <SchemaForm v-if="plugin?.settings && pluginHas('device')" part="main" group="device" :specs="plugin.settings" :model-value="form.settings" :self-id="form.id"
                    @update:model-value="form.settings = $event ?? {}" />
        </div>
        <p v-if="powerBound" class="cfg-hint" data-testid="on-power-hint">
          <i18n-t keypath="settings.device.onPower.line" scope="global">
            <template #label><b>{{ $t('settings.device.onPower.label') }}</b></template>
            <template #hint>{{ onPowerHint ?? $t('settings.device.onPower.none') }}</template>
          </i18n-t>
        </p>
      </DeviceSection>

      <DeviceSection v-if="hasGroup('trips')" name="trips" :title="$t('settings.device.section.trips')" :summary="summaries.trips" v-model:open="open.trips">
        <SchemaForm part="main" group="trips" :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                    @update:model-value="form.params = $event ?? {}" />
      </DeviceSection>

      <DeviceSection v-if="controlled || pluginHas('control')" name="control" :title="$t('settings.device.section.control')" :summary="summaries.control" v-model:open="open.control">
        <div v-if="controlled" class="cfg-grid">
          <SchemaField name="control" :show-key="false" :spec="controlSpec" :model-value="form.control || undefined" @update:model-value="form.control = $event ?? null" />
        </div>
        <SchemaForm v-if="Object.keys(switchSpecs).length" :specs="switchSpecs" :model-value="connectionValues" :self-id="form.id" @update:model-value="setLinks(switchSpecs, $event)" />
        <SchemaForm v-if="hasGroup('control')" part="main" group="control" :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                    @update:model-value="form.params = $event ?? {}" />
        <div v-for="c in controlCaps" :key="c.cap" class="cfg-cap" :data-cap="c.cap">
          <div class="cfg-cap-name">{{ backendText(cfg.capabilityTitle(c.cap)) }}</div>
          <SchemaForm part="main" :specs="bindingSpecs(c)" :model-value="form.capabilities[c.cap]"
                      :key-prefix="c.cap + ':'" :show-keys="false" @update:model-value="setBinding(c.cap, $event)" />
        </div>
        <SchemaForm v-if="plugin?.settings && pluginHas('control')" part="main" group="control" :specs="plugin.settings" :model-value="form.settings" :self-id="form.id"
                    @update:model-value="form.settings = $event ?? {}" />
      </DeviceSection>

      <DeviceSection v-if="isMeter || hasGroup('costs')" name="costs" :title="isMeter ? $t('settings.device.section.tariffs') : $t('settings.device.section.costs')"
                     :summary="summaries.costs" v-model:open="open.costs">
        <template v-if="isMeter">
          <p class="cfg-hint">{{ $t('settings.device.meter.tariffs') }}</p>
          <SchemaForm :specs="tariffSpecs" :model-value="tariffValues" :self-id="form.id" @update:model-value="setTariffs" />
        </template>
        <SchemaForm v-else part="main" group="costs" :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                    @update:model-value="form.params = $event ?? {}" />
      </DeviceSection>

      <DeviceSection v-if="!isSensor" name="learning" :title="learns ? $t('settings.device.section.learning') : $t('settings.device.section.past')" :summary="summaries.learning" v-model:open="open.learning">
        <SchemaForm v-if="hasGroup('learning')" part="main" group="learning" :specs="paramSpecs" :model-value="form.params" :self-id="form.id"
                    @update:model-value="form.params = $event ?? {}" />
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
        <HistoryImportSection v-model="form.history" :category="form.category" :capabilities="form.capabilities"
                              :stored-id="isNew ? null : form.id" :baseline="isBaseline" />
      </DeviceSection>

      <DeviceSection name="expert" :title="$t('settings.device.section.expert')" :summary="expertCount ? $t('settings.form.countSet', { n: expertCount }) : ''" v-model:open="open.expert">
        <div class="cfg-grid">
          <ChangeDeviceId v-if="!isNew" :device-id="form.id" :disabled="dirty" @done="idChanged" />
          <div v-if="!isNew" class="cfg-hint cfg-wide">{{ dirty ? $t('settings.idChange.saveFirst') : $t('settings.device.idHint') }} · <code class="cfg-key">{{ yamlKey('category', form.category) }}</code> <code class="cfg-key">{{ yamlKey('type', form.type) }}</code></div>
          <div v-else class="cfg-field">
            <label class="cfg-label"><span class="cfg-name">{{ $t('settings.id.label') }}<span class="cfg-req">*</span></span>
              <input type="text" v-model.trim="form.id" :placeholder="$t('settings.device.idPlaceholder')"
                     autocapitalize="off" spellcheck="false" @input="idTyped = true" />
            </label>
            <div v-if="idProblem" class="ev-error">{{ idProblem }}</div>
            <div v-else class="cfg-hint">{{ $t('settings.device.idHintNew') }} · <code class="cfg-key">{{ yamlKey('category', form.category) }}</code> <code class="cfg-key">{{ yamlKey('type', form.type) }}</code></div>
          </div>
        </div>
        <h4 v-if="expertIn(paramSpecs)">{{ backendText(categorySchema?.title) }}</h4>
        <SchemaForm v-if="expertIn(paramSpecs)" part="expert" :specs="paramSpecs" :model-value="form.params" :self-id="form.id" :context="{ metered_by: form.metered_by }"
                    :key-prefix="form.category + ':'" @update:model-value="form.params = $event ?? {}" />
        <template v-if="plugin">
          <h4 v-if="expertIn(plugin.settings)">{{ $t('settings.device.section.connection') }}</h4>
          <SchemaForm v-if="plugin.settings" part="expert" :specs="plugin.settings" :model-value="form.settings" :self-id="form.id"
                      :key-prefix="form.type + ':'" extras @update:model-value="form.settings = $event ?? {}" />
          <JsonEditor v-else kind="dict" :model-value="form.settings" @update:model-value="form.settings = $event ?? {}" />
        </template>
        <div v-for="c in details" :key="c.cap" class="cfg-cap" :data-cap="c.cap">
          <div class="cfg-cap-name">{{ c.cap === 'power_setpoint' ? $t('settings.device.controlDetails') : $t('settings.device.readDetails', { value: backendText(cfg.capabilityTitle(c.cap)) }) }} <code class="cfg-key">{{ c.cap }}</code></div>
          <SchemaForm part="expert" :specs="bindingSpecs(c)" :model-value="form.capabilities[c.cap]"
                      :key-prefix="c.cap + ':'" extras @update:model-value="setBinding(c.cap, $event)" />
        </div>
        <h4>{{ $t('settings.device.section.other') }}</h4>
        <SchemaForm part="expert" :specs="isSensor ? { ha_discovery: moreSpecs.ha_discovery } : moreSpecs" :model-value="moreValues" :self-id="form.id"
                    @update:model-value="setMore" />
      </DeviceSection>
    </FormShell>
  </template>
</template>
