<script setup lang="ts">
import { fetchIdChanges, type ConfigDevice, type IdQuestion } from '../api'
import { computed, onMounted, provide, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { injectStatus } from '../composables/useStatus'
import { fmtDevicePower, fmtPower } from '../lib/format'
import { KIND_ICONS } from '../lib/purposes'
import HomeAssistantIcon from '../components/HomeAssistantIcon.vue'
import DeviceForm from './DeviceForm.vue'
import type { Notice } from './notice'
import { useConfig } from './useConfig'
import { FOCUS_FIELD } from './fields/scope'

// The devices of config.yaml grouped by category; a row opens the device's form.
const emit = defineEmits<{ notice: [message: Notice | null] }>()

const cfg = useConfig()
/** The device (null: a new one, of *category*) while a form is open. */
const editing = ref<{ device: ConfigDevice | null, category: string | null, section?: string | null } | null>(null)

const imported = computed(() => cfg.file.value?.imported ?? [])
const all = computed(() => [...(cfg.file.value?.devices ?? []), ...(cfg.file.value?.imported ?? [])])
const name = (id: string) => all.value.find(d => d.id === id)?.label || id
const groups = computed(() => (cfg.schema.value?.categories ?? [])
  .map(c => ({ ...c, devices: (cfg.file.value?.devices ?? []).filter(d => d.category === c.category) }))
  .filter(g => g.devices.length))

// What a row says about the device's connections.
function links(d: ConfigDevice): string[] {
  const out: string[] = []
  if (d.category === 'meter' && !d.metered_by) out.push(t('settings.devices.link.grid'))
  if (d.metered_by) out.push(t('settings.devices.link.behind', { name: name(d.metered_by) }))
  if (d.controlled_by) out.push(t('settings.devices.link.controlledBy', { name: name(d.controlled_by) }))
  if (d.included_in) out.push(t('settings.devices.link.includedIn', { name: name(d.included_in) }))
  if (d.params?.default_vehicle) out.push(t('settings.devices.link.defaultVehicle', { name: name(String(d.params.default_vehicle)) }))
  const controls = cfg.file.value?.devices.find(o => o.controlled_by === d.id)
  if (controls) out.push(t('settings.devices.link.controls', { name: name(controls.id) }))
  return out
}
// What a device does right now, so the right one is recognised in the list.
const live = injectStatus()
function nowText(d: ConfigDevice): string {
  const s = live.value?.devices?.find(v => v.device_id === d.id)
  if (!s) return ''
  if (s.available === false && d.category !== 'charger') return t('devices.badge.notResponding')
  if (s.learning || (s.is_virtual && s.forecast_power_w != null)) return fmtDevicePower(s)
  return s.power_w == null ? '' : fmtPower(Math.abs(s.power_w))
}
function open(device: ConfigDevice | null, category: string | null = null, section: string | null = null) {
  emit('notice', null)
  editing.value = { device, category, section }
  window.scrollTo({ top: 0 })
}
function done(message: Notice) {
  editing.value = null
  emit('notice', message)
  loadQuestions()
}
// The open "is it the same device?" questions, asked once for the list so a
// form opens with its question already in place.
const idQuestions = ref<IdQuestion[] | null>(null)
async function loadQuestions() {
  try { idQuestions.value = (await fetchIdChanges()).questions } catch { idQuestions.value = null }
}
onMounted(loadQuestions)
const questionOf = (d: ConfigDevice | null) =>
  !d || !idQuestions.value ? undefined : idQuestions.value.find(q => q.device_id === d.id) ?? null
// A link from elsewhere (…/settings/devices?device=<id>, e.g. from the
// Savings page) opens that device's form once the configuration is loaded.
const route = useRoute()
const router = useRouter()
// `section` opens a card of it, `field` marks a setting (settings search);
// `add=<category>` starts a new device.
const focusField = ref<string | null>(null)
provide(FOCUS_FIELD, computed(() => focusField.value))
const text = (v: unknown) => (typeof v === 'string' && v ? v : null)
watch(() => [route.query.device, route.query.add, all.value.length] as const, ([id, add]) => {
  if (!id && !add) return
  const device = id ? all.value.find(d => d.id === id) : null
  if (id && !device) return
  focusField.value = text(route.query.field)
  open(device ?? null, device ? null : text(add), text(route.query.section))
  router.replace({ query: {} })
}, { immediate: true })
</script>

<template>
  <DeviceForm v-if="editing" :key="editing.device?.id ?? 'new'" :device="editing.device" :category="editing.category" :section="editing.section"
              :id-question="questionOf(editing.device)"
              @done="done" @cancel="editing = null" @notice="emit('notice', $event)" />
  <template v-else>
    <div class="cfg-toolbar">
      <span class="cfg-hint">{{ $t('settings.devices.hint') }}</span>
      <span class="ev-actions-spacer"></span>
      <RouterLink class="btn btn-neutral" to="/settings/energy-dashboard">{{ $t('settings.devices.fromHa') }}</RouterLink>
      <button class="btn btn-primary" @click="open(null)">{{ $t('settings.devices.add') }}</button>
    </div>
    <div v-for="g in groups" :key="g.category" class="panel full">
      <div class="cfg-group-head">
        <component :is="KIND_ICONS[g.category]" class="size-4 self-center" aria-hidden="true" />
        <h2>{{ backendText(g.title) }}</h2>
        <span class="ev-actions-spacer"></span>
        <button class="btn btn-neutral cfg-mini" :aria-label="$t('settings.devices.addOfCategory', { category: backendText(g.title) })" @click="open(null, g.category)">{{ $t('settings.devices.addShort') }}</button>
      </div>
      <div class="cfg-list">
        <button v-for="d in g.devices" :key="d.id" type="button" class="cfg-row" @click="open(d)">
          <span class="cfg-row-main">
            <span class="dev-label">{{ d.label || d.id }}</span>
          </span>
          <span class="cfg-row-meta">
            <span class="pill cfg-type">{{ backendText(cfg.pluginTitle('device', d.type ?? '')) }}</span>
            <span v-for="l in links(d)" :key="l" class="cfg-link">{{ l }}</span>
          </span>
          <span class="cfg-now">{{ nowText(d) }}</span>
          <span class="cfg-row-edit">{{ $t('settings.actions.edit') }}</span>
        </button>
      </div>
    </div>
    <div class="panel full" data-testid="dashboard-devices">
      <div class="cfg-group-head">
        <HomeAssistantIcon class="size-4 self-center" aria-hidden="true" />
        <h2>{{ $t('settings.dashboard.title') }}</h2>
        <span class="ev-actions-spacer"></span>
        <RouterLink class="btn btn-neutral cfg-mini" to="/settings/energy-dashboard">{{ $t('settings.dashboard.choose') }}</RouterLink>
      </div>
      <p class="cfg-hint">{{ imported.length ? $t('settings.dashboard.listHint') : $t('settings.dashboard.offer') }}</p>
      <div class="cfg-list">
        <button v-for="d in imported" :key="d.id" type="button" class="cfg-row" @click="open(d)">
          <span class="cfg-row-main"><span class="dev-label">{{ d.label || d.id }}</span></span>
          <span class="cfg-row-meta"><span class="cfg-link">{{ $t(`settings.dashboard.use.${d.params?.purpose === 'heating_cooling' ? 'heating_cooling' : 'appliance'}`) }}</span></span>
          <span class="cfg-now">{{ nowText(d) }}</span>
          <span class="cfg-row-edit">{{ $t('settings.actions.view') }}</span>
        </button>
      </div>
    </div>
    <div v-if="!groups.length" class="panel full" style="color:var(--muted-foreground)">{{ $t('settings.devices.empty') }}</div>
  </template>
</template>
