<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import type { LearnedItem } from '../api'
import { fetchLearned } from '../api'
import { isDeviceModel } from '../lib/learned/types'
import ControllableDeviceCard from '../components/devices/ControllableDeviceCard.vue'
import DeviceCard from '../components/devices/DeviceCard.vue'
import DeviceControls from '../components/devices/DeviceControls.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import LearnedModel from '../components/learned/LearnedModel.vue'
import LedgerBasis from '../components/devices/LedgerBasis.vue'
import TimeSection from '../components/TimeSection.vue'
import { useControllable } from '../composables/useControllable'
import { useDeviceEnergy } from '../composables/useDeviceEnergy'
import { isPart, useLiveDevices } from '../composables/useLiveDevices'
import { usePageTitle } from '../composables/usePageTitle'
import { deviceLink, deviceNav, learnedDeviceId } from '../lib/deviceLinks'
import { energyLine } from '../lib/energy'
import { fmt, fmtPower } from '../lib/format'
import { fmtPricePerKwh } from '../lib/money'
import { learnedHasForecast, learnedTitle } from '../lib/learned'
import { CONTROL_TITLES, controlLevel, KIND_TITLES } from '../lib/purposes'
import { navItem } from '../nav'
import { chargerOccupant, chargers, vehicles } from '../stores/inventory'
import { injectStatus, injectRefresh } from '../composables/useStatus'
import { t } from '../i18n'

// One device.  Every kind of device has the same page: its timeline on top
// (measured, plan and outlook on one axis, with the price), then in the order
// of time: now (state and control), future (what the plan does now and why,
// the forecast), past (what it saved, what was learned from it).  A section the device has nothing for
// says why, instead of being left out.
const route = useRoute()
const router = useRouter()
const status = injectStatus()
const refresh = injectRefresh()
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
  () => device.value?.label ?? (status.value ? t('devices.page.unknown') : ''),
  () => {
    const item = navItem(nav.value)
    return item ? [{ title: item.title, to: item.to }] : []
  },
  nav,
)

// ── plan and learned models of this device ──
const { entryOf, refresh: loadPlan } = useControllable()
const planned = computed(() => entryOf(id.value) ?? null)
const learned = ref<LearnedItem[]>([])
const learnedLoaded = ref(false)

async function loadLearned() {
  try {
    learned.value = (await fetchLearned({ deviceId: id.value })).filter(isDeviceModel).filter(i => learnedDeviceId(i) === id.value)
  } catch { /* the section says that nothing is learned */ }
  learnedLoaded.value = true
  // A link from the Learning overview points at this section.
  if (route.hash === '#learned' && learned.value.length) {
    await nextTick()
    document.getElementById('learned')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}
onMounted(loadLearned)
watch(id, loadLearned)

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
    case 'pv': return t('devices.page.noFuture.pv')
    case 'meter': return t('devices.page.noFuture.meter')
    case 'sensor': return t('devices.page.noFuture.sensor')
    case 'charger': return t('devices.page.noFuture.charger')
    default: return t('devices.page.noFuture.other')
  }
})
// A consumer without a meter: what its forecast expects it to draw now.
const expected = computed(() => (device.value?.is_virtual && device.value.forecast_power_w != null
  ? t('devices.page.expectedNow', { power: fmtPower(device.value.forecast_power_w) }) : null))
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
  if (level.value !== 'measured') return t('devices.page.noSavings.notYet')
  return t('devices.page.noSavings.measured')
})
const noLearned = computed(() => {
  switch (category.value) {
    case 'meter': case 'sensor': case 'charger':
      return t('devices.page.noLearned.kind')
    case 'pv': return t('devices.page.noLearned.pv')
    default: return t('devices.page.noLearned.notYet')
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
            <div><dt>{{ $t('devices.page.kind') }}</dt><dd>{{ KIND_TITLES[category ?? ''] ?? $t('devices.page.device') }}</dd></div>
            <div><dt>Nornwatt</dt><dd data-testid="control-level">{{ calculated ? $t('devices.page.calculated') : device.is_virtual ? $t('devices.page.derived') : CONTROL_TITLES[level] }}</dd></div>
            <template v-if="calculated">
              <div data-testid="calculated-from">
                <dt>{{ $t('devices.page.consumptionBehind') }}</dt>
                <dd>
                  {{ calculated.meters.join(', ') }}
                  <span v-if="calculated.solar.length" class="link-row-sub calc-part">+ {{ calculated.solar.join(', ') }}</span>
                  <span v-if="calculated.batteries.length" class="link-row-sub calc-part"> {{ $t('devices.page.minusBatteries', { names: calculated.batteries.join(', ') }) }}</span>
                </dd>
              </div>
              <div data-testid="taken-off">
                <dt>{{ $t('devices.page.takenOff') }}</dt>
                <dd>{{ calculated.takenOff.length ? calculated.takenOff.join(', ') : $t('devices.page.none') }}</dd>
              </div>
            </template>
            <div v-if="through" data-testid="switched-through">
              <dt>{{ $t('devices.page.switchedThrough') }}</dt>
              <dd>
                {{ through.label ?? through.device_id }}
                <span class="link-row-sub">· {{ fmtPower(through.power_w) }}{{ through.available === false ? ` · ${$t('devices.card.notResponding')}` : '' }}</span>
              </dd>
            </div>
            <div v-if="unbound" data-testid="unbound-power-sensor">
              <dt>{{ $t('devices.page.powerSensor') }}</dt>
              <dd>
                <i18n-t keypath="devices.page.unbound" scope="global">
                  <template #entity><code>{{ unbound.entity }}</code></template>
                </i18n-t>
                <span class="link-row-sub block"><i18n-t keypath="devices.page.bindIt" scope="global">
                  <template #settings><RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: unbound.switchId } }">{{ $t('devices.page.switchSettings') }}</RouterLink></template>
                </i18n-t></span>
              </dd>
            </div>
            <template v-if="ledger">
              <div>
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
                <dt title="What the energy in the battery cost to store, including the battery's wear for each stored kWh">Paid for the stored energy, incl. wear</dt>
                <dd data-testid="ledger-paid">{{ fmtPricePerKwh(ledger.paid_per_kwh) }}</dd>
=======
                <dt>{{ $t('devices.page.stored') }}</dt>
                <dd>{{ $t('devices.page.storedOf', { stored: fmt(ledger.stored_energy_kwh, 1), capacity: fmt(ledger.capacity_kwh, 1) }) }}</dd>
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
              </div>
              <div>
                <dt :title="$t('devices.page.paidHint')">{{ $t('devices.page.paid') }}</dt>
                <dd data-testid="ledger-paid">{{ ledger.paid_eur_per_kwh == null ? '—' : $t('devices.unit.ct', { ct: fmt(ledger.paid_eur_per_kwh * 100, 1) }) }}</dd>
              </div>
              <div>
                <dt :title="$t('devices.page.valueHint')">{{ $t('devices.page.value') }}</dt>
                <dd><LedgerBasis :entry="ledger" :label="device.label ?? id" @saved="refresh" /></dd>
              </div>
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
              <div v-if="ledger.wear_per_kwh != null" data-testid="device-wear">
                <dt title="The share of the purchase price that the capacity lost over the rated cycles stands for, per kWh stored">Wear per stored kWh</dt>
                <dd>{{ fmtPricePerKwh(ledger.wear_per_kwh) }}
                  <span v-if="ledger.trade_margin_per_kwh" class="link-row-sub">· trades must gain {{ fmtPricePerKwh(ledger.trade_margin_per_kwh) }} more</span>
                  <span class="link-row-sub block">Only the capacity lost counts as wear. The margin keeps thin grid trades out of the plan; it is no cost.</span></dd>
=======
              <div v-if="ledger.wear_eur_per_kwh != null" data-testid="device-wear">
                <dt :title="$t('devices.page.wearHint')">{{ $t('devices.page.wear') }}</dt>
                <dd>{{ $t('devices.unit.ct', { ct: fmt(ledger.wear_eur_per_kwh * 100, 1) }) }}
                  <span v-if="ledger.trade_margin_eur_per_kwh" class="link-row-sub">· {{ $t('devices.page.tradeMargin', { ct: fmt(ledger.trade_margin_eur_per_kwh * 100, 1) }) }}</span>
                  <span class="link-row-sub block">{{ $t('devices.page.wearNote') }}</span></dd>
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
              </div>
            </template>
            <div v-if="defaultCar">
              <dt>{{ $t('devices.page.defaultCar') }}</dt>
              <dd><RouterLink class="section-link" :to="'/cars/' + encodeURIComponent(defaultCar.vehicle_id)">{{ defaultCar.label }} ›</RouterLink></dd>
            </div>
            <div v-if="device.available === false && !resting">
              <dt>{{ $t('devices.page.state') }}</dt><dd class="bad">{{ $t('devices.badge.notResponding') }}</dd>
            </div>
          </dl>
        </DeviceCard>
      </div>
      <DeviceControls :device-id="id" @changed="refresh(); loadPlan()" />
    </TimeSection>

    <TimeSection when="future" :hint="$t('devices.page.futureHint')">
      <div v-if="planned" class="full panel" data-testid="device-plan">
        <h3>{{ $t('devices.page.plan') }}</h3>
        <div class="ctrl-list">
          <ControllableDeviceCard :device="planned" :chart="false" />
        </div>
      </div>
      <div v-for="item in forecasts" :key="item.id" class="full panel" data-testid="device-forecast">
        <h3>{{ $t('devices.page.forecast') }}</h3>
        <LearnedModel :item="item" part="forecast" />
      </div>
      <p v-if="!planned && !forecasts.length && learnedLoaded" class="section-note" data-testid="device-future-none">
        {{ noFuture }}
        <RouterLink v-if="category === 'pv' || category === 'meter'" class="section-link" to="/plan">{{ $t('devices.page.planLink') }}</RouterLink>
        <RouterLink v-if="defaultCar" class="section-link" :to="'/cars/' + encodeURIComponent(defaultCar.vehicle_id)">{{ defaultCar.label }} ›</RouterLink>
      </p>
    </TimeSection>

    <TimeSection when="past" :hint="$t('devices.page.pastHint')">
      <p v-if="category === 'battery'" id="saved" class="section-note" data-testid="device-savings-link">
        <b>{{ $t('devices.page.savedLead') }}</b> {{ $t('devices.page.savedBatteries') }}
        <RouterLink class="section-link" to="/batteries#saved">{{ $t('devices.page.batterySavingsLink') }}</RouterLink>
      </p>
      <p v-else-if="category === 'charger' && defaultCar" id="saved" class="section-note" data-testid="device-savings-link">
        <b>{{ $t('devices.page.savedLead') }}</b> {{ $t('devices.page.savedCharger') }}
        <RouterLink class="section-link" :to="'/cars/' + encodeURIComponent(defaultCar.vehicle_id) + '#saved'">{{ defaultCar.label }} ›</RouterLink>
      </p>
      <DeviceSavings v-else :group="id" :reason="noSavings ?? undefined" />

      <div v-for="item in learned" id="learned" :key="item.id" class="full panel">
        <h3>{{ $t('devices.page.learned') }}<span class="link-row-sub"> · {{ learnedTitle(item) }}</span></h3>
        <LearnedModel :item="item" part="learned" @refresh="loadLearned" />
      </div>
      <p v-if="learnedLoaded && !learned.length" class="section-note" data-testid="device-learned-none">
        <b>{{ $t('devices.page.learnedLead') }}</b> {{ noLearned }}
      </p>
    </TimeSection>

    <p class="footnote">
      <RouterLink class="section-link" to="/settings/devices">{{ $t('devices.page.changeInSettings') }}</RouterLink>
    </p>
  </div>

  <div v-else-if="status && !device" class="panel empty-state">
    <h2>{{ $t('devices.page.unknownTitle', { id }) }}</h2>
    <p>{{ $t('devices.page.unknownText') }}</p>
    <RouterLink class="btn btn-neutral" to="/devices">{{ $t('devices.page.allDevices') }}</RouterLink>
  </div>
  <div v-else class="text-muted-foreground py-4 text-sm">{{ $t('devices.loading') }}</div>
</template>

<style scoped>
.calc-part { white-space: normal; }
</style>
