<script setup lang="ts">
import type { ControllableDevice } from '../../api'
import { computed } from 'vue'
import { Info } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { isDark } from '../../composables/useTheme'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { modeName } from '../../lib/deviceNow'
import { expectedNote } from '../../lib/expected'
import { fmt } from '../../lib/format'
import { planLayout, planTraces } from '../../lib/planChart'
import PlotlyChart from '../PlotlyChart'

// What the plan does with one device now and why, what it changes next,
// and (with `chart`) the plan as a small chart (lib/planChart).
const props = withDefaults(defineProps<{
  /** The device's entry of /api/controllable. */
  device: ControllableDevice
  /** The plan's chart; off where the device's timeline shows the plan. */
  chart?: boolean
}>(), { chart: true })

// The colours come from the theme: build again when it changes.
const plot = computed(() => { void isDark.value; return planTraces(props.device) })
const isVehicle = computed(() => props.device.category === 'vehicle')
const chartLayout = computed(() => { void isDark.value; return planLayout(props.device, plot.value) })

// Nothing to draw: no power planned in any step.  One line says so
// instead of an empty chart; a car's chart is always drawn (its prices
// and charge level over the horizon), with the line next to it.
const nothingPlanned = computed(() => {
  const steps = props.device.plan?.steps ?? []
  return !steps.some(s => Math.abs(s.planned_kw ?? 0) > 0.0005)
})
const showChart = computed(() => props.chart && (isVehicle.value || !nothingPlanned.value))
const horizonHours = computed(() => Math.round((props.device.plan?.steps ?? []).length / 4))
const nothingText = computed(() => {
  if (isVehicle.value) {
    if (!props.device.connected) return null  // the note says it (expectedText)
    return t('devices.plan.noCharging', { hours: fmt(horizonHours.value, 0) })
  }
  return t('devices.plan.nothing', { hours: fmt(horizonHours.value, 0) })
})

const modePillClass = computed(() => {
  const m = props.device.plan?.current_mode ?? ''
  if (m === 'run' || m === 'charge_from_grid' || m === 'charge_from_pv'
    || m === 'charge_phase2' || m === 'force_charging') return 'pill pill-ok'
  if (m === 'discharge' || m === 'grid_feed_in') return 'pill pill-warn'
  return 'pill pill-off'
})

const modeLabel = computed(() => modeName(props.device.plan?.current_mode))

const liveValue = computed(() => {
  if (props.device.category === 'thermal_load') {
    const v = props.device.current_value
    return v != null ? `${fmt(v, 1)} ${props.device.unit}` : '—'
  }
  const soc = props.device.soc_pct
  const pw  = props.device.power_w
  const socStr = soc != null ? `${fmt(soc, 0)}%` : '—'
  const kwStr  = pw  != null ? ` ${pw >= 0 ? '+' : ''}${fmt(pw / 1000, 2)} kW` : ''
  return socStr + kwStr
})

const nextChange = computed(() => {
  const nc = props.device.plan?.next_change
  if (!nc) return null
  const m = nc.in_minutes ?? 0
  const mode = modeName(nc.mode)
  return m < 60
    ? t('devices.plan.nextInMinutes', { mode, n: m })
    : t('devices.plan.nextInHours', { mode, n: fmt(m / 60, 1) })
})

const currentReason = computed(() => props.device.plan?.current_reason ?? null)

// A car that is not plugged in: the plan it is expected to get (or why
// there is none), as a note above its chart.  Without the chart (the
// car's timeline shows the plan) the timeline has the note.
const expectedText = computed(() => (props.chart && isVehicle.value && !props.device.connected
  ? expectedNote(props.device.expected, props.device.not_expected) ?? expectedNote(null, { reason: '' })
  : null))
</script>

<template>
  <div class="ctrl-row">
    <div class="ctrl-row-header">
      <span class="ctrl-label">{{ device.label }}</span>
      <span class="ctrl-live">{{ liveValue }}</span>
      <span :class="modePillClass">{{ modeLabel }}</span>
      <!-- Why the plan does this now: behind a button, tap or click to read. -->
      <PopoverRoot v-if="currentReason">
        <PopoverTrigger class="ctrl-why" :aria-label="$t('devices.why')" :title="$t('devices.why')">
          <Info :size="15" />
        </PopoverTrigger>
        <PopoverPortal>
          <PopoverContent side="bottom" align="start" :side-offset="4" class="ctrl-reason">
            {{ backendText(currentReason) }}
          </PopoverContent>
        </PopoverPortal>
      </PopoverRoot>
      <span v-if="nextChange" class="ctrl-next">{{ nextChange }}</span>
    </div>
    <p v-if="expectedText" class="link-row-sub" style="white-space:normal;padding:2px 0 4px" data-testid="expected-session">{{ expectedText }}</p>
    <p v-if="nothingPlanned && nothingText" class="link-row-sub" style="white-space:normal;padding:2px 0 8px" data-testid="nothing-planned">{{ nothingText }}</p>
    <PlotlyChart v-if="showChart" compact :traces="plot.traces" :layout="chartLayout" height="120px" data-testid="plan-chart" />
  </div>
</template>
