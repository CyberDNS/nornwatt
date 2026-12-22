<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { t } from '@/i18n'
import { modeName } from '@/lib/deviceNow'
import { fmt, fmtDevicePower } from '@/lib/format'

// One device's live state: availability, power, state of charge and, when the
// controller steers it, what it is told to do right now.
interface Setpoint {
  setpoint_w?: number | null
  mode?: string | null
  category?: string | null
  grid_allowed?: boolean | null
  export_allowed?: boolean | null
  /** Observe mode: what would be sent; nothing is. */
  observed?: boolean
}
const props = defineProps<{
  device: {
    device_id: string
    label?: string
    category?: string | null
    power_w?: number | null
    is_virtual?: boolean
    forecast_power_w?: number | null
    soc_pct?: number | null
    available?: boolean
    control?: string | null
    sp?: Setpoint
  }
  /** Route of the device's page; makes the name a link. */
  to?: string
  /** A line under the name: what the device is doing in its own words
   *  ("18.6 °C", "Banzert plugged in", "through Aquarium Cooler Plug"). */
  note?: string | null
  /** The device answers nothing because nothing is connected (a charger
   *  without a car): not a fault. */
  resting?: boolean
  /** What the device did today ("consumed 1.24 kWh · peak 2.10 kW"). */
  today?: string | null
}>()

const CHARGING = ['run', 'charge_from_grid', 'charge_from_pv', 'charge_phase2', 'force_charging']
const pill = computed(() => {
  const mode = props.device.sp?.mode ?? ''
  if (CHARGING.includes(mode)) return 'pill pill-ok'
  if (mode === 'discharge' || mode === 'grid_feed_in') return 'pill pill-warn'
  return 'pill pill-off'
})

const setpoint = computed(() => {
  const s = props.device.sp
  if (!s || s.setpoint_w == null) return '—'
  // Charger sentinel values are not real watts: show the charging mode instead.
  if (s.category === 'charger') {
    if (s.setpoint_w > 500) return `${fmt(s.setpoint_w, 0)} W`
    return s.setpoint_w > 0 ? t('devices.card.pvMode') : t('devices.card.stopped')
  }
  return `${fmt(s.setpoint_w, 0)} W`
})
/** What is sent; in observe mode what would be sent. */
const sent = computed(() => (props.device.sp?.observed && props.device.sp.setpoint_w != null
  ? t('devices.card.wouldSend', { setpoint: setpoint.value }) : setpoint.value))
</script>

<template>
  <div class="dev-card">
    <div class="dev-card-header">
      <span
        class="status-dot" :class="device.available ? 'on' : resting ? 'idle' : 'off'"
        :title="device.available ? $t('devices.card.online') : resting ? $t('devices.card.nothingConnected') : $t('devices.card.notResponding')"
      />
      <RouterLink v-if="to" :to="to" class="dev-label ev-label-link">{{ device.label ?? device.device_id }}</RouterLink>
      <span v-else class="dev-label">{{ device.label ?? device.device_id }}</span>
      <span
        v-if="device.control === 'observe'" class="pill pill-off" data-testid="observing-chip"
        :title="$t('devices.card.observingHint')"
      >{{ $t('devices.badge.observing') }}</span>
      <span class="dev-power" :class="{ producing: (device.power_w ?? 0) < 0 }">{{ fmtDevicePower(device) }}</span>
    </div>
    <div v-if="note" class="dev-note">{{ note }}</div>
    <div v-if="device.soc_pct != null" class="soc-row">
      <span class="soc-num">{{ fmt(device.soc_pct, 0) }}%</span>
      <div class="soc-bar">
        <div class="soc-fill" :style="{ width: Math.min(Math.max(device.soc_pct, 0), 100) + '%' }" />
      </div>
    </div>
    <div v-if="device.sp && !resting" class="dev-sp">
      <span :class="pill">{{ device.sp.mode == null ? '—' : modeName(device.sp.mode) }}</span>
      <span class="dev-sp-w">{{ sent }}</span>
      <span v-if="device.sp.grid_allowed != null" class="dev-flag" :class="{ off: !device.sp.grid_allowed }">
        {{ $t('devices.card.grid', { mark: device.sp.grid_allowed ? '✓' : '✗' }) }}
      </span>
      <span v-if="device.sp.export_allowed != null" class="dev-flag" :class="{ off: !device.sp.export_allowed }">
        {{ $t('devices.card.export', { mark: device.sp.export_allowed ? '✓' : '✗' }) }}
      </span>
    </div>
    <div v-if="today" class="dev-stat" data-testid="device-today">{{ $t('devices.today', { today }) }}</div>
    <slot />
  </div>
</template>

<style scoped>
.dev-note { color: var(--muted-foreground); font-size: .82rem; margin-top: 2px; }
.status-dot.idle { background: var(--muted-foreground); opacity: .45; }
</style>
