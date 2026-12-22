<script setup lang="ts">
import type { ConfigDevice } from '../api'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import DeviceForm from './DeviceForm.vue'
import type { Notice } from './notice'
import { useConfig } from './useConfig'

// The devices of config.yaml grouped by category; a row opens the device's form.
const emit = defineEmits<{ notice: [message: Notice | null] }>()

const cfg = useConfig()
/** The device (null: a new one, of *category*) while a form is open. */
const editing = ref<{ device: ConfigDevice | null, category: string | null } | null>(null)

const all = computed(() => [...(cfg.file.value?.devices ?? []), ...(cfg.file.value?.imported ?? [])])
const name = (id: string) => all.value.find(d => d.id === id)?.label || id
const groups = computed(() => (cfg.schema.value?.categories ?? [])
  .map(c => ({ ...c, devices: all.value.filter(d => d.category === c.category) }))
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
  if (d.default) out.push(t('settings.devices.link.defaultMeter'))
  const meter = d.category === 'meter'
  if (d.import_tariff) {
    out.push(t(meter ? 'settings.devices.link.purchase' : 'settings.devices.link.ownPurchase', { tariff: d.import_tariff }))
  }
  if (d.export_tariff) {
    out.push(t(meter ? 'settings.devices.link.feedIn' : 'settings.devices.link.ownFeedIn', { tariff: d.export_tariff }))
  }
  return out
}
function open(device: ConfigDevice | null, category: string | null = null) {
  emit('notice', null)
  editing.value = { device, category }
  window.scrollTo({ top: 0 })
}
function done(message: Notice) {
  editing.value = null
  emit('notice', message)
}
// A link from elsewhere (…/settings/devices?device=<id>, e.g. from the
// Savings page) opens that device's form once the configuration is loaded.
const route = useRoute()
const router = useRouter()
watch(() => [route.query.device, all.value.length] as const, ([id]) => {
  if (!id) return
  const device = all.value.find(d => d.id === id)
  if (!device) return
  open(device)
  router.replace({ query: { ...route.query, device: undefined } })
}, { immediate: true })
</script>

<template>
  <DeviceForm v-if="editing" :key="editing.device?.id ?? 'new'" :device="editing.device" :category="editing.category"
              @done="done" @cancel="editing = null" />
  <template v-else>
    <div class="cfg-toolbar">
      <span class="cfg-hint">{{ $t('settings.devices.hint') }}</span>
      <span class="ev-actions-spacer"></span>
      <button class="btn btn-primary" @click="open(null)">{{ $t('settings.devices.add') }}</button>
    </div>
    <div v-for="g in groups" :key="g.category" class="panel full">
      <div class="cfg-group-head">
        <h2>{{ backendText(g.title) }}</h2>
        <span class="cfg-hint">{{ backendText(g.description) }}</span>
        <span class="ev-actions-spacer"></span>
        <button class="btn btn-neutral cfg-mini" :aria-label="$t('settings.devices.addOfCategory', { category: backendText(g.title) })" @click="open(null, g.category)">{{ $t('settings.devices.addShort') }}</button>
      </div>
      <div class="cfg-list">
        <button v-for="d in g.devices" :key="d.id" type="button" class="cfg-row" @click="open(d)">
          <span class="cfg-row-main">
            <span class="dev-label">{{ d.label || d.id }}</span>
            <span class="ev-device-id">{{ d.id }}</span>
          </span>
          <span class="cfg-row-meta">
            <span class="pill cfg-type">{{ backendText(cfg.pluginTitle('device', d.type ?? '')) }}</span>
            <span v-if="d.imported" class="pill pill-warn">{{ $t('settings.devices.energyDashboard') }}</span>
            <span v-for="l in links(d)" :key="l" class="cfg-link">{{ l }}</span>
          </span>
          <span class="cfg-row-edit">{{ d.imported ? $t('settings.actions.view') : $t('settings.actions.edit') }}</span>
        </button>
      </div>
    </div>
    <div v-if="!groups.length" class="panel full" style="color:var(--muted-foreground)">{{ $t('settings.devices.empty') }}</div>
  </template>
</template>
