<script setup lang="ts">
import type { DashboardSource } from '../api'
import type { Binding } from './deviceFormModel'
import type { Choice } from './setup'
import { computed, provide, reactive, ref, watch } from 'vue'
import { postConfigSetup } from '../api'
import NumberInput from '../components/NumberInput.vue'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { fmtPricePerKwh } from '../lib/money'
import { KIND_ICONS } from '../lib/purposes'
import PowerCheck from './PowerCheck.vue'
import { USED_ENTITIES } from './fields/scope'
import { type Notice, notice } from './notice'
import { bindingForm } from './powerBinding'
import { categoryOf, gridMeter, missingOf, setupChange, startChoices } from './setup'
import { levelValue } from './tradeLevels'
import { useConfig } from './useConfig'

// The grid, solar systems and batteries of the Energy dashboard: what was
// found with its live value, a question only where something is missing, and
// one button that adds them all (POST /api/config/setup).
const props = defineProps<{ sources: DashboardSource[] }>()
const emit = defineEmits<{ notice: [message: Notice | null], saved: [] }>()

const cfg = useConfig()
const existing = computed(() => ({ devices: cfg.file.value?.devices ?? [], tariffs: cfg.tariffs.value }))
const choices = ref<Choice[]>([])
watch(() => props.sources, (s) => { choices.value = startChoices(s, existing.value) }, { immediate: true })
/** The entries whose power sensor is being chosen by hand. */
const picking = reactive<Record<string, boolean>>({})
const errors = ref<string[]>([])
const busy = ref(false)

const labelOf = (id: string | null) => cfg.devices.value.find(d => d.id === id)?.label ?? id ?? ''
const hasGrid = computed(() => gridMeter(existing.value) != null)
const twoWay = (c: Choice) => c.source.kind !== 'solar'
const specs = computed(() => cfg.schema.value?.plugins.find(p => p.type === 'homeassistant_sensor')?.bindings?.power_w ?? {})
const batterySpecs = computed(() => cfg.schema.value?.plugins.find(p => p.type === 'homeassistant_battery')?.bindings?.power_w ?? {})
const powerSpecs = (c: Choice) => bindingForm(c.source.kind === 'battery' ? batterySpecs.value : specs.value, twoWay(c), c.power)
const readable = (c: Choice) => !!(c.power?.entity || c.power?.import_entity)
// Sensors of the same Home Assistant devices are offered first.
provide(USED_ENTITIES, computed(() => choices.value.flatMap(c => [c.source.key, c.power?.entity, c.power?.import_entity, c.soc])
  .filter((e): e is string => typeof e === 'string')))

// One meter counts the whole house.
function setRole(c: Choice, role: string) {
  if (role === 'grid') for (const o of choices.value) if (o.source.kind === 'grid') o.role = 'part'
  c.role = role as Choice['role']
}
const chosen = computed(() => choices.value.filter(c => c.add))
const missing = computed(() => chosen.value.map(c => ({ c, what: missingOf(c) })).filter(m => m.what.length)
  .map(m => t('settings.setup.missingOf', { name: m.c.name || t(`settings.setup.name.${m.c.source.kind}`), what: m.what.join(', ') })))
// Everything is behind the meter at the grid connection.
const needsGrid = computed(() => chosen.value.length > 0 && !hasGrid.value && !chosen.value.some(c => c.source.kind === 'grid' && c.role === 'grid'))

async function save() {
  busy.value = true
  const params = cfg.schema.value?.categories.find(c => c.category === 'battery')?.params ?? {}
  const initial = Object.fromEntries(Object.entries(params).filter(([, s]) => s.initial !== undefined).map(([k, s]) => [k, s.initial]))
  initial.trade_margin_per_kwh = levelValue('balanced', Number(cfg.schema.value?.money_scale ?? 1))
  const n = chosen.value.length
  const res = await postConfigSetup({ ...setupChange(choices.value, existing.value, initial), revision: cfg.file.value?.revision })
  busy.value = false
  errors.value = res.ok ? [] : res.errors
  if (!res.ok) return
  await cfg.load()
  emit('notice', notice(t('settings.setup.saved', { n }, n), t('settings.setup.savedWaiting', { n }, n)))
  emit('saved')
}
</script>

<template>
  <section class="panel cfg-form" data-testid="source-setup">
    <div class="cfg-form-head"><h2>{{ $t('settings.setup.title') }}</h2></div>
    <p class="cfg-note">{{ $t('settings.setup.intro') }}</p>
    <div class="cfg-dash">
      <div v-for="c in choices" :key="c.source.key" class="cfg-src" :data-source="c.source.key">
        <label class="cfg-src-head">
          <input v-if="!c.source.device_id" v-model="c.add" type="checkbox" />
          <component :is="KIND_ICONS[categoryOf(c.source.kind)]" class="size-5" aria-hidden="true" />
          <span class="cfg-dash-name">{{ c.name }} <span v-if="c.source.sensor" class="cfg-hint">{{ c.source.sensor }}</span></span>
          <span v-if="c.source.device_id" class="cfg-hint">
            <i18n-t keypath="settings.dashboard.own" scope="global">
              <template #device><RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: c.source.device_id } }">{{ labelOf(c.source.device_id) }}</RouterLink></template>
            </i18n-t>
          </span>
        </label>
        <p v-if="c.source.device_id && c.source.power_missing" class="cfg-hint" data-testid="source-power-missing">
          {{ $t('settings.setup.powerMissing', { sensor: c.source.power?.entity ?? `${c.source.power?.import_entity}, ${c.source.power?.export_entity}` }) }}
          <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: c.source.device_id } }">{{ $t('settings.setup.addPower', { device: labelOf(c.source.device_id) }) }}</RouterLink>
        </p>
        <p v-if="!c.source.device_id && !c.add" class="cfg-hint" data-testid="source-maybe-set-up">{{ $t('settings.setup.maybeSetUp') }}</p>
        <div v-if="c.add && !c.source.device_id" class="cfg-src-body">
          <div class="cfg-grid">
            <div class="cfg-field"><label class="cfg-label"><span class="cfg-name">{{ $t('settings.device.name') }}</span>
              <input v-model="c.name" type="text" /></label></div>
            <div v-if="c.source.kind === 'grid'" class="cfg-field"><label class="cfg-label"><span class="cfg-name">{{ $t('settings.setup.counts') }}</span>
              <select :value="c.role" @change="setRole(c, ($event.target as HTMLSelectElement).value)">
                <option value="grid" :disabled="hasGrid">{{ $t('settings.setup.role.grid') }}</option>
                <option value="part">{{ $t('settings.setup.role.part') }}</option>
              </select></label></div>
            <template v-if="c.source.kind === 'battery'">
              <div class="cfg-field"><div class="cfg-label" role="group" :aria-label="$t('settings.setup.soc')"><span class="cfg-name">{{ $t('settings.setup.soc') }}<span class="cfg-req">*</span></span>
                <EntityPicker :model-value="c.soc" :domains="['sensor', 'number', 'input_number']" :units="['%']" :aria-label="$t('settings.setup.soc')" @update:model-value="c.soc = $event as string | undefined" /></div></div>
              <div class="cfg-field"><label class="cfg-label"><span class="cfg-name">{{ $t('settings.setup.field.capacity') }}<span class="cfg-req">*</span></span>
                <NumberInput v-model="c.capacity" /></label></div>
              <div class="cfg-field"><label class="cfg-label"><span class="cfg-name">{{ $t('settings.setup.field.charge') }}<span class="cfg-req">*</span></span>
                <NumberInput v-model="c.charge" /></label></div>
              <div class="cfg-field"><label class="cfg-label"><span class="cfg-name">{{ $t('settings.setup.field.discharge') }}<span class="cfg-req">*</span></span>
                <NumberInput v-model="c.discharge" /></label></div>
            </template>
          </div>
          <div class="cfg-src-power">
            <span class="cfg-name">{{ $t('settings.setup.power') }}</span>
            <SchemaForm v-if="picking[c.source.key] || !c.source.power" part="main" :specs="powerSpecs(c)" :model-value="c.power" :show-keys="false"
                        @update:model-value="c.power = $event as Binding | undefined" />
            <span v-else class="cfg-hint">{{ c.power?.entity ?? `${c.power?.import_entity}, ${c.power?.export_entity}` }}
              <button type="button" class="cfg-entity-all" @click="picking[c.source.key] = true">{{ $t('settings.setup.otherSensor') }}</button></span>
            <PowerCheck v-if="readable(c)" :category="categoryOf(c.source.kind)" :two-way="twoWay(c)" :binding="c.power" @update:binding="c.power = $event" />
          </div>
          <template v-if="c.source.kind === 'grid' && c.source.price">
            <label v-if="c.source.price.import != null || c.source.price.export != null" class="cfg-live-flip">
              <input v-model="c.prices" type="checkbox" />
              {{ c.source.price.import != null && c.source.price.export != null
                ? $t('settings.setup.bothPrices', { price: fmtPricePerKwh(c.source.price.import), back: fmtPricePerKwh(c.source.price.export) })
                : c.source.price.import != null ? $t('settings.setup.importPrice', { price: fmtPricePerKwh(c.source.price.import) })
                  : $t('settings.setup.exportPrice', { back: fmtPricePerKwh(c.source.price.export) }) }}
            </label>
            <p v-if="c.source.price.import_entity" class="cfg-hint">
              {{ $t('settings.setup.priceEntity', { entity: c.source.price.import_entity }) }}
              <RouterLink class="section-link" to="/settings/tariffs">{{ $t('settings.setup.toPrices') }}</RouterLink>
            </p>
          </template>
          <p v-if="c.source.kind === 'battery'" class="cfg-hint">{{ $t('settings.setup.batteryNote') }}</p>
        </div>
      </div>
    </div>
    <ul v-if="errors.length" class="cfg-errors" role="alert"><li v-for="e in errors" :key="e">{{ backendText(e) }}</li></ul>
    <div v-if="chosen.length" class="cfg-actions">
      <button type="button" class="btn btn-primary" :disabled="busy || !chosen.length || missing.length > 0 || needsGrid" @click="save">
        {{ busy ? $t('settings.actions.applying') : $t('settings.setup.add', { n: chosen.length }, chosen.length) }}</button>
      <span v-if="needsGrid" class="cfg-hint">{{ $t('settings.setup.needsGrid') }}</span>
      <span v-else-if="missing.length" class="cfg-hint" data-testid="setup-missing">{{ $t('settings.device.needed', { list: missing.join('; ') }) }}</span>
    </div>
  </section>
</template>
