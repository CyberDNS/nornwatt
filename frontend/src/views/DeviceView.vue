<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '../composables/usePowerFlow'
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { fetchControllable, fetchLearned } from '../api.js'
import ControllableDeviceCard from '../components/ControllableDeviceCard.vue'
import DeviceCard from '../components/DeviceCard.vue'
import DeviceControls from '../components/DeviceControls.vue'
import DeviceSavings from '../components/DeviceSavings.vue'
import DeviceTimeline from '../components/DeviceTimeline.vue'
import LearnedModel from '../components/LearnedModel.vue'
import LedgerBasis from '../components/LedgerBasis.vue'
import TimeSection from '../components/TimeSection.vue'
import { useDeviceEnergy } from '../composables/useDeviceEnergy'
import { isPart, useLiveDevices } from '../composables/useLiveDevices'
import { usePageTitle } from '../composables/usePageTitle'
import { planVersion } from '../composables/useStatus.js'
import { deviceLink, deviceNav, learnedDeviceId } from '../lib/deviceLinks'
import { energyLine } from '../lib/energy'
import { fmt, fmtPower } from '../lib/format'
import { learnedHasForecast, learnedTitle } from '../lib/learned'
import { CONTROL_TITLES, controlLevel, KIND_TITLES } from '../lib/purposes'
import { navItem } from '../nav'
import { chargerOccupant, chargers, vehicles } from '../stores/inventory'

// One device.  Every kind of device has the same page: its timeline on top
// (measured, plan and outlook on one axis, with the price), then in the order
// of time: now (state and control), future (what the plan does now and why,
// the forecast), past (what it saved, what was learned from it).  A section the device has nothing for
// says why, instead of being left out.
/* eslint-disable @typescript-eslint/no-explicit-any */
const route = useRoute()
const router = useRouter()
const status = inject('status') as Ref<Status | null>
const refresh = inject('refresh') as () => Promise<void>
const devices = useLiveDevices(status)
const { today } = useDeviceEnergy()

const id = computed(() => String(route.params.id ?? ''))
const device = computed(() => devices.value.find(d => d.device_id === id.value) ?? null)
const category = computed(() => device.value?.category ?? null)
const timelineDevices = computed(() => [{ device_id: id.value, category: category.value, label: device.value?.label }])

// A switch that executes another device's plan is part of that device.
watch(device, (d) => {
  if (d && isPart(d)) router.replace({ path: deviceLink(d), hash: route.hash })
}, { immediate: true })
/** The switch this device is switched through. */
const through = computed(() => devices.value.find(d => d.device_id === device.value?.controlled_by) ?? null)

// A power sensor of the switch's Home Assistant device that is not bound:
// bound, its power is measured and its power while on learned.
const unbound = computed(() => {
  const own = device.value?.unbound_power_sensor
  if (own) return { entity: own, switchId: id.value }
  const via = through.value?.unbound_power_sensor
  return via ? { entity: via, switchId: through.value!.device_id } : null
})

const nav = computed(() => deviceNav(device.value))
usePageTitle(
  () => device.value?.label ?? (status.value ? 'Unknown device' : ''),
  () => {
    const item = navItem(nav.value)
    return item ? [{ title: item.title, to: item.to }] : []
  },
  nav,
)

// ── plan and learned models of this device ──
const planned = ref<any | null>(null)
const learned = ref<any[]>([])
const learnedLoaded = ref(false)
let timer: ReturnType<typeof setInterval> | undefined

async function loadPlan() {
  try {
    planned.value = ((await fetchControllable())?.devices ?? []).find((d: any) => d.device_id === id.value) ?? null
  } catch { /* keep the last plan */ }
}
async function loadLearned() {
  try {
    learned.value = (await fetchLearned({ deviceId: id.value })).filter((i: any) => learnedDeviceId(i) === id.value)
  } catch { /* the section says that nothing is learned */ }
  learnedLoaded.value = true
  // A link from the Learning overview points at this section.
  if (route.hash === '#learned' && learned.value.length) {
    await nextTick()
    document.getElementById('learned')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}
function load() { loadPlan(); loadLearned() }
onMounted(() => { load(); timer = setInterval(loadPlan, 60_000) })
onUnmounted(() => clearInterval(timer))
watch(id, load)
watch(planVersion, loadPlan)

const forecasts = computed(() => learned.value.filter(learnedHasForecast))

// ── battery: what is stored and what it cost ──
const ledger = computed(() => (status.value?.ledger ?? []).find(l => l.device_id === id.value) ?? null)

// ── charger: who charges here ──
const charger = computed(() => chargers.value.find(c => c.charger_id === id.value) ?? null)
const defaultCar = computed(() => vehicles.value.find(v => v.vehicle_id === charger.value?.default_vehicle) ?? null)
const resting = computed(() => category.value === 'charger' && charger.value != null && !charger.value.plugged)

const note = computed(() => {
  if (category.value === 'charger') return chargerOccupant(id.value) || null
  if (expected.value) return expected.value
  if (planned.value?.current_value != null) return `${fmt(planned.value.current_value, 1)} ${planned.value.unit ?? ''}`
  return null
})

const level = computed(() => (device.value ? controlLevel(device.value) : 'measured'))

// ── why a section has nothing ──
const noFuture = computed(() => {
  switch (category.value) {
    case 'pv': return 'Nothing is planned for a PV system: what it is expected to produce is the solar forecast in the timeline above, from the forecast service set up under Settings.'
    case 'meter': return 'A meter is measured, not planned: what it measured is in the timeline above. What is expected to flow through the grid connection is on the Plan page.'
    case 'sensor': return 'A sensor is an input for other devices; nothing is planned for it.'
    case 'charger': return 'Charging is planned for the car that is plugged in here; the plan is on the car\'s page.'
    default: return 'Nornwatt does not control this device and has no forecast for it yet.'
  }
})
// A consumer without a meter: what its forecast expects it to draw now.
const expected = computed(() => (device.value?.is_virtual && device.value.forecast_power_w != null
  ? `about ${fmtPower(device.value.forecast_power_w)} expected now (not measured)` : null))
// The household baseline: what it is calculated from, by name.
const calculated = computed(() => {
  const c = device.value?.calculated_from
  if (!c) return null
  const names = (ids: string[]) => ids.map(i => devices.value.find(d => d.device_id === i)?.label ?? i)
  return { meters: names(c.meters), solar: names(c.solar), batteries: names(c.batteries), takenOff: names(c.taken_off) }
})
const noSavings = computed(() => {
  if (category.value === 'battery') return null // linked to the batteries together, below
  if (category.value === 'charger') return null
  if (level.value !== 'measured') return 'nothing is booked for this device yet. The first figures appear a few minutes after the start.'
  return 'Nornwatt only measures this device. It decides nothing here, so there is nothing it could have saved.'
})
const noLearned = computed(() => {
  switch (category.value) {
    case 'meter': case 'sensor': case 'charger':
      return 'nothing is learned about this kind of device.'
    case 'pv': return 'the solar forecast is not a learned one. With the learned solar forecast, what Nornwatt found out about the PV system appears here.'
    default: return 'nothing is learned about this device yet.'
  }
})
</script>

<template>
  <div v-if="device && !isPart(device)" :key="id">
    <DeviceTimeline :devices="timelineDevices" />

    <TimeSection when="now">
      <div class="full device-now">
        <DeviceCard :device="device" :note="note" :resting="resting" :today="energyLine(category, today[id])" class="bg-card">
          <dl class="facts">
            <div><dt>Kind</dt><dd>{{ KIND_TITLES[category ?? ''] ?? 'Device' }}</dd></div>
            <div><dt>Nornwatt</dt><dd data-testid="control-level">{{ calculated ? 'Calculated, not measured' : device.is_virtual ? 'No meter of its own, derived' : CONTROL_TITLES[level] }}</dd></div>
            <template v-if="calculated">
              <div data-testid="calculated-from">
                <dt>Consumption behind</dt>
                <dd>
                  {{ calculated.meters.join(', ') }}
                  <span v-if="calculated.solar.length" class="link-row-sub calc-part">+ {{ calculated.solar.join(', ') }}</span>
                  <span v-if="calculated.batteries.length" class="link-row-sub calc-part"> − battery power of {{ calculated.batteries.join(', ') }}</span>
                </dd>
              </div>
              <div data-testid="taken-off">
                <dt>Minus the devices with their own meter</dt>
                <dd>{{ calculated.takenOff.length ? calculated.takenOff.join(', ') : 'none' }}</dd>
              </div>
            </template>
            <div v-if="through" data-testid="switched-through">
              <dt>Switched through</dt>
              <dd>
                {{ through.label ?? through.device_id }}
                <span class="link-row-sub">· {{ fmtPower(through.power_w) }}{{ through.available === false ? ' · not responding' : '' }}</span>
              </dd>
            </div>
            <div v-if="unbound" data-testid="unbound-power-sensor">
              <dt>Power sensor</dt>
              <dd>
                <code>{{ unbound.entity }}</code> measures it, but is not bound
                <span class="link-row-sub block">Bind it under Power in the
                  <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: unbound.switchId } }">switch's settings ›</RouterLink>:
                  the power is then measured, and the power while on is learned instead of configured.</span>
              </dd>
            </div>
            <template v-if="ledger">
              <div><dt>Stored</dt><dd>{{ fmt(ledger.stored_energy_kwh, 1) }} of {{ fmt(ledger.capacity_kwh, 1) }} kWh</dd></div>
              <div>
                <dt title="What the energy in the battery cost to store, including the battery's wear for each stored kWh">Paid for the stored energy, incl. wear</dt>
                <dd data-testid="ledger-paid">{{ ledger.paid_eur_per_kwh == null ? '—' : fmt(ledger.paid_eur_per_kwh * 100, 1) + ' ct/kWh' }}</dd>
              </div>
              <div>
                <dt title="What the planner holds a stored kWh to be worth: it starts from what was paid and follows the cheapest price the battery could be refilled at; the plan only discharges when that pays off">Value for planning</dt>
                <dd><LedgerBasis :entry="ledger" :label="device.label ?? id" @saved="refresh" /></dd>
              </div>
              <div v-if="ledger.wear_eur_per_kwh != null" data-testid="device-wear">
                <dt title="The share of the purchase price that the capacity lost over the rated cycles stands for, per kWh stored">Wear per stored kWh</dt>
                <dd>{{ fmt(ledger.wear_eur_per_kwh * 100, 1) }} ct/kWh
                  <span v-if="ledger.trade_margin_eur_per_kwh" class="link-row-sub">· trades must gain {{ fmt(ledger.trade_margin_eur_per_kwh * 100, 1) }} ct/kWh more</span>
                  <span class="link-row-sub block">Only the capacity lost counts as wear. The margin keeps thin grid trades out of the plan; it is no cost.</span></dd>
              </div>
            </template>
            <div v-if="defaultCar">
              <dt>Default car</dt>
              <dd><RouterLink class="section-link" :to="'/cars/' + encodeURIComponent(defaultCar.vehicle_id)">{{ defaultCar.label }} ›</RouterLink></dd>
            </div>
            <div v-if="device.available === false && !resting"><dt>State</dt><dd class="bad">Not responding</dd></div>
          </dl>
        </DeviceCard>
      </div>
      <DeviceControls :device-id="id" @changed="refresh(); loadPlan()" />
    </TimeSection>

    <TimeSection when="future" hint="what is planned and expected">
      <div v-if="planned" class="full panel" data-testid="device-plan">
        <h3>Plan</h3>
        <div class="ctrl-list">
          <ControllableDeviceCard :device="planned" :chart="false" />
        </div>
      </div>
      <div v-for="item in forecasts" :key="item.id" class="full panel" data-testid="device-forecast">
        <h3>Forecast</h3>
        <LearnedModel :item="item" part="forecast" />
      </div>
      <p v-if="!planned && !forecasts.length && learnedLoaded" class="section-note" data-testid="device-future-none">
        {{ noFuture }}
        <RouterLink v-if="category === 'pv' || category === 'meter'" class="section-link" to="/plan">Plan ›</RouterLink>
        <RouterLink v-if="defaultCar" class="section-link" :to="'/cars/' + encodeURIComponent(defaultCar.vehicle_id)">{{ defaultCar.label }} ›</RouterLink>
      </p>
    </TimeSection>

    <TimeSection when="past" hint="what it saved and what was learned from it">
      <p v-if="category === 'battery'" id="saved" class="section-note" data-testid="device-savings-link">
        <b>What it saved:</b> the batteries are accounted for together, as one storage: which battery took or gave a
        kilowatt-hour does not change what the house paid.
        <RouterLink class="section-link" to="/batteries#saved">Savings of the batteries ›</RouterLink>
      </p>
      <p v-else-if="category === 'charger' && defaultCar" id="saved" class="section-note" data-testid="device-savings-link">
        <b>What it saved:</b> what charging here saved is shown with the car.
        <RouterLink class="section-link" :to="'/cars/' + encodeURIComponent(defaultCar.vehicle_id) + '#saved'">{{ defaultCar.label }} ›</RouterLink>
      </p>
      <DeviceSavings v-else :group="id" :reason="noSavings ?? undefined" />

      <div v-for="item in learned" id="learned" :key="item.id" class="full panel">
        <h3>What was learned<span class="link-row-sub"> · {{ learnedTitle(item) }}</span></h3>
        <LearnedModel :item="item" part="learned" @refresh="loadLearned" />
      </div>
      <p v-if="learnedLoaded && !learned.length" class="section-note" data-testid="device-learned-none">
        <b>What was learned:</b> {{ noLearned }}
      </p>
    </TimeSection>

    <p class="footnote">
      <RouterLink class="section-link" to="/settings/devices">Change this device in Settings ›</RouterLink>
    </p>
  </div>

  <div v-else-if="status && !device" class="panel empty-state">
    <h2>Unknown device “{{ id }}”</h2>
    <p>It may have been renamed or removed.</p>
    <RouterLink class="btn btn-neutral" to="/devices">All devices</RouterLink>
  </div>
  <div v-else class="text-muted-foreground py-4 text-sm">Loading…</div>
</template>

<style scoped>
.calc-part { white-space: normal; }
</style>
