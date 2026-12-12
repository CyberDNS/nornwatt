<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '../composables/usePowerFlow'
import { Check } from '@lucide/vue'
import { computed, inject } from 'vue'
import { RouterLink } from 'vue-router'
import DeviceGroupCard from '../components/DeviceGroupCard.vue'
import DeviceNow from '../components/DeviceNow.vue'
import DeviceTimeline from '../components/DeviceTimeline.vue'
import EnergyFlow from '../components/EnergyFlow.vue'
import EnergyFlowsPanel from '../components/EnergyFlowsPanel.vue'
import ObservingBanner from '../components/ObservingBanner.vue'
import PowerChargeStatus from '../components/PowerChargeStatus.vue'
import { useCars } from '../composables/useCars'
import { usePowerFlow } from '../composables/usePowerFlow'
import { tariffRow, useToday } from '../composables/useToday'
import { savedWords, toneClass, windowName } from '../lib/savings'
import { useLiveDevices } from '../composables/useLiveDevices'
import { deviceLink } from '../lib/deviceLinks'
import type { DeviceNowRow } from '../lib/deviceNow'
import { applianceNow, batteryNow, carNow, heatingNow } from '../lib/deviceNow'
import { devicePowerW, fmt, fmtEur } from '../lib/format'
import { PURPOSE_ICONS, purposeOf } from '../lib/purposes'

// Home: the house at a glance, now and next.  What flows where right now,
// each device with what it does and what the plan changes next, the house
// on one timeline (past, now, plan, outlook, the price below), today's
// figures and where the energy went.  Every device has its own page.
const status = inject('status') as Ref<Status | null>
const { tiles, batterySocPct } = usePowerFlow(status)
const { energy, tariffs, cost, savings, selfSufficiency, controllable } = useToday(status)
const { cars, chargers } = useCars()

// ── nothing configured yet: the first steps instead of empty charts ──
const configuration = computed(() => status.value?.configuration)
const firstStart = computed(() => configuration.value?.state === 'running' && configuration.value.devices === 0)
const homeAssistant = computed(() => configuration.value?.homeassistant ?? null)

// ── the devices by what they are for, each a DeviceNow row ──
/* eslint-disable @typescript-eslint/no-explicit-any */
const live = useLiveDevices(status, { primary: true })
const entry = (id: string) => controllable.value.find((c: any) => c.device_id === id)
const batteries = computed(() => live.value.filter(d => purposeOf(d) === 'storage')
  .map(d => ({ row: batteryNow(d, entry(d.device_id)), to: deviceLink(d) })))
const heating = computed(() => live.value.filter(d => purposeOf(d) === 'heating_cooling')
  .map(d => ({ row: heatingNow(d, entry(d.device_id)), to: deviceLink(d) })))
// A car's power is its charger's: taken from the live status (streamed), so
// it is as fresh as the rest of the page, else what /api/vehicles said.
const chargerPowerW = (id: string | null | undefined) =>
  id ? live.value.find(d => d.device_id === id)?.power_w : undefined
const carRows = computed(() => cars.value.map((ev: any) => ({
  row: carNow(ev.charger_id && ev.connected
    ? { ...ev, power_w: chargerPowerW(ev.charger_id) ?? ev.power_w }
    : ev, entry(ev.vehicle_id)),
  to: '/cars/' + encodeURIComponent(ev.vehicle_id) })))
const guest = computed<DeviceNowRow | null>(() => {
  const at = chargers.value.find((c: any) => c.session?.guest)
  if (!at) return null
  const w = at.power_w ?? 0
  return { id: 'guest', label: 'Guest car', kind: 'car', active: w > 50, powerW: w, estimated: false,
    badges: [...(w > 50 ? [{ text: 'Charging', tone: 'on' as const, icon: 'charge' as const }] : []),
      { text: at.label, tone: 'info', icon: 'plug' }],
    maxW: null, maxOutW: null, socPct: null, targetPct: null, value: null, goal: null, next: null, warning: null }
})
/** The power a card's devices are drawn against when one has no maximum of
 *  its own: the largest of them, at least 1 kW. */
const scale = (rows: { row: DeviceNowRow }[]) => Math.max(1000, ...rows.map(r => Math.abs(r.row.powerW)))
// The appliances drawing power right now, the largest first.  A consumer
// without a meter counts with what its forecast expects.
const drawn = (d: Parameters<typeof devicePowerW>[0]) => devicePowerW(d) ?? 0
const APPLIANCES_SHOWN = 4
const appliances = computed(() => live.value.filter(d => purposeOf(d) === 'appliance'))
const running = computed(() => appliances.value.filter(d => drawn(d) > 5).sort((a, b) => drawn(b) - drawn(a))
  .slice(0, APPLIANCES_SHOWN).map(d => ({ row: applianceNow(d, entry(d.device_id)), to: deviceLink(d) })))
const appliancesRest = computed(() => appliances.value.length - running.value.length)

// ── today in figures ──
const kwh = (v: number | null | undefined) => (v == null ? '—' : `${fmt(v, v < 10 ? 2 : 1)} kWh`)
const tariffRows = computed(() => tariffs.value.map(t => ({ ...t, ...tariffRow(t) })))

</script>

<template>
  <div v-if="firstStart" class="home">
    <section class="panel full welcome" aria-label="Get started" data-testid="first-start">
      <h2>Welcome to Nornwatt</h2>
      <p class="text-muted-foreground text-sm">
        Nothing is set up yet. Add your devices and Nornwatt starts planning: when to charge
        the battery and the car, and when to run the loads, at the lowest cost.
      </p>
      <ol class="steps">
        <li>
          <span class="step-mark" :class="{ done: homeAssistant }">
            <Check v-if="homeAssistant" class="size-4" /><template v-else>1</template>
          </span>
          <span class="min-w-0 flex-1">
            <span class="block font-medium">Home Assistant</span>
            <span v-if="homeAssistant" class="link-row-sub" data-testid="ha-connection">Connected to {{ homeAssistant.label }}</span>
            <span v-else class="link-row-sub">Optional: needed for devices that are in Home Assistant.</span>
          </span>
          <RouterLink v-if="!homeAssistant" to="/settings/connections" class="btn btn-neutral">Connect</RouterLink>
        </li>
        <li>
          <span class="step-mark">2</span>
          <span class="min-w-0 flex-1">
            <span class="block font-medium">Add your first device</span>
            <span class="link-row-sub">Start with the meter at the grid connection, then PV, battery, car and loads.</span>
          </span>
          <RouterLink to="/settings/devices" class="btn btn-primary" data-testid="add-first-device">Add a device</RouterLink>
        </li>
        <li>
          <span class="step-mark">3</span>
          <span class="min-w-0 flex-1">
            <span class="block font-medium">Your tariff</span>
            <span class="link-row-sub">What electricity costs, so the plan can find the cheap hours.</span>
          </span>
          <RouterLink to="/settings/tariffs" class="btn btn-neutral">Add a tariff</RouterLink>
        </li>
      </ol>
    </section>
  </div>
  <div v-else class="home">
    <ObservingBanner />
    <div class="home-grid">
      <section class="panel area-now" aria-label="Power flow">
        <div class="panel-head">
          <h2>Right now</h2>
          <RouterLink to="/devices" class="section-link">All devices ›</RouterLink>
        </div>
        <EnergyFlow v-if="tiles.length" :tiles="tiles" :battery-soc-pct="batterySocPct" />
        <p v-else class="text-muted-foreground py-10 text-center text-sm">Waiting for the first readings…</p>
        <div v-if="status?.power_charges" id="power-charges" class="mt-3">
          <PowerChargeStatus :pc="status.power_charges" />
        </div>
      </section>

      <div class="group-tiles area-devices" data-testid="group-tiles">
        <DeviceGroupCard v-if="batteries.length" title="Batteries" :icon="PURPOSE_ICONS.storage" to="/batteries">
          <DeviceNow v-for="b in batteries" :key="b.row.id" :row="b.row" :to="b.to" :scale-w="scale(batteries)" />
        </DeviceGroupCard>
        <DeviceGroupCard
          v-if="cars.length || guest" title="Cars" :icon="PURPOSE_ICONS.mobility" to="/cars"
          data-testid="home-cars"
        >
          <DeviceNow v-for="c in carRows" :key="c.row.id" :row="c.row" :to="c.to" :scale-w="11000" />
          <DeviceNow v-if="guest" :row="guest" to="/cars" :scale-w="11000" />
        </DeviceGroupCard>
        <DeviceGroupCard v-if="heating.length" title="Heating and cooling" :icon="PURPOSE_ICONS.heating_cooling" to="/heating">
          <DeviceNow v-for="h in heating" :key="h.row.id" :row="h.row" :to="h.to" :scale-w="scale(heating)" />
        </DeviceGroupCard>
        <DeviceGroupCard v-if="appliances.length" title="Appliances" :icon="PURPOSE_ICONS.appliance" to="/appliances">
          <DeviceNow v-for="a in running" :key="a.row.id" :row="a.row" :to="a.to" :scale-w="scale(running)" />
          <template #foot>
            <p class="link-row-sub group-foot">
              <template v-if="!running.length">Nothing is running.</template>
              <template v-else-if="appliancesRest > 0">{{ appliancesRest }} more, idle or small</template>
            </p>
          </template>
        </DeviceGroupCard>
      </div>

      <DeviceTimeline house class="area-timeline">
        <template #title>
          <h2>The house</h2>
          <RouterLink to="/plan" class="section-link house-plan-link">Full plan ›</RouterLink>
        </template>
      </DeviceTimeline>

      <section class="panel area-today" aria-label="Today in figures" data-testid="today-figures">
        <h2>Today so far</h2>
        <dl class="figures">
          <div><dt>Solar produced</dt><dd>{{ kwh(energy?.solar) }}</dd></div>
          <div><dt>Used in the house</dt><dd>{{ kwh(energy?.used) }}</dd></div>
          <div><dt>From the grid</dt><dd>{{ kwh(energy?.imported) }}</dd></div>
          <div><dt>To the grid</dt><dd>{{ kwh(energy?.exported) }}</dd></div>
          <div title="Share of the energy the house took in today that was its own solar production">
            <dt>From own solar</dt>
            <dd>{{ selfSufficiency == null ? '—' : fmt(selfSufficiency * 100, 0) + ' %' }}</dd>
          </div>
          <div><dt>Cost</dt><dd>{{ fmtEur(cost) }}</dd></div>
          <div v-if="tariffs.length > 1" class="figures-wide" data-testid="today-tariffs">
            <dt>From the grid, by tariff</dt>
            <table class="tariff-table">
              <tr v-for="t in tariffRows" :key="t.tariff_id">
                <th scope="row">
                  {{ t.title }}
                  <span v-if="t.sub" class="link-row-sub">{{ t.sub }}</span>
                </th>
                <td>{{ kwh(t.import_kwh) }}</td>
                <td>{{ fmtEur(t.cost_eur) }}</td>
              </tr>
            </table>
          </div>
          <div class="figures-wide" data-testid="saving-windows">
            <dt class="saving-head">
              Saved by planning
              <RouterLink to="/savings" class="section-link">Savings ›</RouterLink>
            </dt>
            <dd class="saving-row">
              <span v-for="w in savings" :key="w.days" :data-testid="`saving-${w.days}d`">
                <span :class="['saving-value', toneClass(savedWords(w.saving).tone)]">{{ savedWords(w.saving).text }}</span>
                <span class="link-row-sub">{{ windowName(w.days) }}</span>
              </span>
              <span v-if="!savings.length" class="text-muted-foreground text-sm">—</span>
            </dd>
          </div>
        </dl>
      </section>

      <EnergyFlowsPanel class="area-flows" />
    </div>
  </div>
</template>

<style scoped>
/* A phone reads it in order: now, the devices, the house, today, the flows.
   A desktop puts today's figures next to "Right now". */
.home-grid { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "now" "devices" "timeline" "today" "flows"; }
@media (min-width: 1000px) {
  .home-grid { grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr);
    grid-template-areas: "now today" "devices devices" "timeline timeline" "flows flows"; }
}
.home-grid > * { min-width: 0; }
.home-grid .group-tiles { margin-bottom: 0; align-items: start; }
.home-grid :deep(.device-timeline) { margin-bottom: 0; }
.area-now { grid-area: now; }
.area-devices { grid-area: devices; }
.area-timeline { grid-area: timeline; }
.area-today { grid-area: today; }
.area-flows { grid-area: flows; }
.group-foot { white-space: normal; padding: 6px 4px 0; }
.house-plan-link { margin-left: 0; }
.figures { display: grid; grid-template-columns: 1fr 1fr; gap: 14px 18px; }
.figures dt { color: var(--muted-foreground); font-size: .76rem; }
.figures dd { font-size: 1.25rem; font-weight: 650; letter-spacing: -.01em; font-variant-numeric: tabular-nums; }
.figures-wide { grid-column: 1 / -1; padding-top: 12px; border-top: 1px solid var(--border); }
.figures-wide dd { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; }
.saving-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 4px; }
.saving-row { display: grid !important; grid-template-columns: repeat(3, minmax(0, 1fr)); }
.saving-row > span { display: flex; flex-direction: column; }
.saving-value { font-size: 1.25rem; }
.tariff-table { width: 100%; margin-top: 4px; font-size: .9rem; font-variant-numeric: tabular-nums; }
.tariff-table th { text-align: left; font-weight: 600; padding: 3px 0; color: var(--foreground); }
.tariff-table th .link-row-sub { display: block; font-weight: 400; white-space: normal; }
.tariff-table td { text-align: right; padding: 3px 0 3px 14px; white-space: nowrap; vertical-align: top; }
.welcome { display: flex; flex-direction: column; gap: 12px; max-width: 760px; }
.steps { display: flex; flex-direction: column; gap: 0; margin-top: 4px; }
.steps li { display: flex; align-items: center; gap: 14px; padding: 12px 0; border-top: 1px solid var(--border); flex-wrap: wrap; }
.step-mark { flex: none; display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; border-radius: 999px; background: var(--muted); color: var(--muted-foreground); font-weight: 650; font-size: .85rem; }
.step-mark.done { background: var(--success-soft); color: var(--success); }
</style>
