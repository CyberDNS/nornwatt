<script setup lang="ts">
import { Check } from '@lucide/vue'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import DeviceGroupCard from '../components/devices/DeviceGroupCard.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import EnergyFlow from '../components/EnergyFlow.vue'
import EnergyFlowsPanel from '../components/EnergyFlowsPanel.vue'
import SetupChecklist from '../components/SetupChecklist.vue'
import ObservingBanner from '../components/ObservingBanner.vue'
import PowerChargeStatus from '../components/PowerChargeStatus.vue'
import { useCars } from '../composables/useCars'
import { useControllable } from '../composables/useControllable'
import { useCarRows } from '../composables/useCarRows'
import { usePowerFlow } from '../composables/usePowerFlow'
import { tariffRow, useToday } from '../composables/useToday'
import { measuredWords, toneClass, waitWords, windowName } from '../lib/savings'
import type { SavingWindow } from '../composables/useToday'
import { scaleOf, useDeviceRows } from '../composables/useDeviceRows'
import { fmt } from '../lib/format'
import { fmtMoney } from '../lib/money'
import { PURPOSE_ICONS } from '../lib/purposes'
import { injectStatus } from '../composables/useStatus'
import AnswerLine from '../components/AnswerLine.vue'
import DetailsFold from '../components/DetailsFold.vue'
import InfoHint from '../components/InfoHint.vue'
import { useAnswer } from '../composables/useAnswer'
import { comingNext } from '../lib/comingNext'

// Home: the house at a glance, now and next.  What flows where right now,
// each device with what it does and what the plan changes next, the house
// on one timeline (past, now, plan, outlook, the price below), today's
// figures and where the energy went.  Every device has its own page.
const status = injectStatus()
const { tiles, batterySocPct } = usePowerFlow(status)
const { energy, tariffs, cost, savings, open, openMeasured, selfSufficiency } = useToday()
/** A saved figure, or that nothing is measured behind it yet. */
const savingText = (w: SavingWindow) => measuredWords(w.saving, w.state, w.since)
/** While no window has a measured result (a fresh installation, the profile's
 *  first day), one line says so instead of three. */
const savingsWait = computed(() => waitWords(savings.value.map(w => ({ saved: w.saving, state: w.state, since: w.since }))))
const { devices: controllable, loaded: planLoaded, now: planNow } = useControllable()
const { cars, chargers } = useCars()

// ── nothing configured yet: the first steps instead of empty charts ──
const configuration = computed(() => status.value?.configuration)
const firstStart = computed(() => configuration.value?.state === 'running' && configuration.value.devices === 0)
const homeAssistant = computed(() => configuration.value?.homeassistant ?? null)

// ── the devices by what they are for, each a DeviceNow row ──
const { rowsOf } = useDeviceRows(status, controllable)
const batteries = computed(() => rowsOf('storage'))
const heating = computed(() => rowsOf('heating_cooling'))
// The cars with their charger's live power, and a guest car plugged in.
const { carRows, guest: guestCar } = useCarRows(status, cars, chargers, controllable)
const guest = computed(() => (guestCar.value?.plugged ? guestCar.value.row : null))
const scale = scaleOf
// The appliances drawing power right now, the largest first.  A consumer
// without a meter counts with what its forecast expects.
const APPLIANCES_SHOWN = 4
const appliances = computed(() => rowsOf('appliance'))
const running = computed(() => appliances.value.filter(a => a.row.powerW > 5)
  .sort((a, b) => b.row.powerW - a.row.powerW).slice(0, APPLIANCES_SHOWN))
const appliancesRest = computed(() => appliances.value.length - running.value.length)

// ── in short: what happens next (and "All fine" when the banner has nothing to say) ──
const answer = useAnswer(() => ({
  devices: configuration.value?.devices ?? 1,
  next: comingNext(controllable.value, planNow.value, 24, 1).items[0] ?? null,
  loaded: planLoaded.value,
  now: planNow.value,
}))

// ── today in figures ──
const kwh = (v: number | null | undefined) => (v == null ? '—' : `${fmt(v, v < 10 ? 2 : 1)} kWh`)
const tariffRows = computed(() => tariffs.value.map(t => ({ ...t, ...tariffRow(t) })))

</script>

<template>
  <div v-if="firstStart" class="home">
    <section class="panel full welcome" :aria-label="$t('home.firstStart.aria')" data-testid="first-start">
      <h2>{{ $t('home.firstStart.welcome') }}</h2>
      <p class="text-muted-foreground text-sm">
        {{ $t('home.firstStart.intro') }}
      </p>
      <ol class="steps">
        <li>
          <span class="step-mark" :class="{ done: homeAssistant }">
            <Check v-if="homeAssistant" class="size-4" /><template v-else>1</template>
          </span>
          <span class="min-w-0 flex-1">
            <span class="block font-medium">Home Assistant</span>
            <span v-if="homeAssistant" class="link-row-sub" data-testid="ha-connection">{{ $t('home.firstStart.connectedTo', { name: homeAssistant.label }) }}</span>
            <span v-else class="link-row-sub">{{ $t('home.firstStart.homeAssistantOptional') }}</span>
          </span>
          <RouterLink v-if="!homeAssistant" to="/settings/connections" class="btn btn-neutral">{{ $t('home.firstStart.connect') }}</RouterLink>
        </li>
        <li>
          <span class="step-mark">2</span>
          <span class="min-w-0 flex-1">
            <span class="block font-medium">{{ $t('home.firstStart.firstDevice') }}</span>
            <span class="link-row-sub">{{ homeAssistant ? $t('home.firstStart.fromHaHint') : $t('home.firstStart.firstDeviceHint') }}</span>
          </span>
          <RouterLink v-if="homeAssistant" to="/settings/energy-dashboard" class="btn btn-primary" data-testid="setup-from-ha">{{ $t('home.firstStart.fromHa') }}</RouterLink>
          <RouterLink to="/settings/devices" class="btn" :class="homeAssistant ? 'btn-neutral' : 'btn-primary'" data-testid="add-first-device">{{ homeAssistant ? $t('home.firstStart.byHand') : $t('home.firstStart.addDevice') }}</RouterLink>
        </li>
        <li>
          <span class="step-mark">3</span>
          <span class="min-w-0 flex-1">
            <span class="block font-medium">{{ $t('home.firstStart.tariff') }}</span>
            <span class="link-row-sub">{{ $t('home.firstStart.tariffHint') }}</span>
          </span>
          <RouterLink to="/settings/tariffs" class="btn btn-neutral">{{ $t('home.firstStart.addTariff') }}</RouterLink>
        </li>
      </ol>
    </section>
  </div>
  <div v-else class="home">
    <AnswerLine :answer="answer" />
    <SetupChecklist />
    <ObservingBanner />
    <div class="home-grid">
      <section class="panel area-now" :aria-label="$t('home.now.aria')">
        <div class="panel-head">
          <h2>{{ $t('home.now.title') }}</h2>
          <RouterLink to="/devices" class="section-link">{{ $t('home.now.allDevices') }}</RouterLink>
        </div>
        <EnergyFlow v-if="tiles.length" :tiles="tiles" :battery-soc-pct="batterySocPct" />
        <p v-else class="empty-note">{{ $t('home.now.waiting') }}</p>
        <div v-if="status?.power_charges" id="power-charges" class="mt-3">
          <PowerChargeStatus :pc="status.power_charges" />
        </div>
      </section>

      <div class="group-tiles area-devices" data-testid="group-tiles">
        <DeviceGroupCard v-if="batteries.length" :title="$t('home.groups.batteries')" :icon="PURPOSE_ICONS.storage" to="/batteries">
          <DeviceNow v-for="b in batteries" :key="b.row.id" :row="b.row" :to="b.to" :scale-w="scale(batteries)" />
        </DeviceGroupCard>
        <DeviceGroupCard
          v-if="cars.length || guest" :title="$t('home.groups.cars')" :icon="PURPOSE_ICONS.mobility" to="/cars"
          data-testid="home-cars"
        >
          <DeviceNow v-for="c in carRows" :key="c.row.id" :row="c.row" :to="c.to" :scale-w="11000" />
          <DeviceNow v-if="guest" :row="guest" to="/cars" :scale-w="11000" />
        </DeviceGroupCard>
        <DeviceGroupCard v-if="heating.length" :title="$t('home.groups.heating')" :icon="PURPOSE_ICONS.heating_cooling" to="/heating">
          <DeviceNow v-for="h in heating" :key="h.row.id" :row="h.row" :to="h.to" :scale-w="scale(heating)" />
        </DeviceGroupCard>
        <DeviceGroupCard v-if="appliances.length" :title="$t('home.groups.appliances')" :icon="PURPOSE_ICONS.appliance" to="/appliances">
          <DeviceNow v-for="a in running" :key="a.row.id" :row="a.row" :to="a.to" :scale-w="scale(running)" />
          <template #foot>
            <p class="link-row-sub group-foot">
              <template v-if="!running.length">{{ $t('home.groups.nothingRunning') }}</template>
              <template v-else-if="appliancesRest > 0">{{ $t('home.groups.moreIdle', { n: fmt(appliancesRest) }) }}</template>
            </p>
          </template>
        </DeviceGroupCard>
      </div>

      <DeviceTimeline house class="area-timeline">
        <template #title>
          <h2>{{ $t('home.house.title') }}</h2>
          <RouterLink to="/plan" class="section-link house-plan-link">{{ $t('home.house.fullPlan') }}</RouterLink>
        </template>
      </DeviceTimeline>

      <section class="panel area-today" :aria-label="$t('home.today.aria')" data-testid="today-figures">
        <h2>{{ $t('home.today.title') }}</h2>
        <dl class="key-figures figures">
          <div><dt>{{ $t('home.today.solar') }}</dt><dd>{{ kwh(energy?.solar) }}</dd></div>
          <div><dt>{{ $t('home.today.used') }}</dt><dd>{{ kwh(energy?.used) }}</dd></div>
          <div><dt>{{ $t('home.today.fromGrid') }}</dt><dd>{{ kwh(energy?.imported) }}</dd></div>
          <div><dt>{{ $t('home.today.toGrid') }}</dt><dd>{{ kwh(energy?.exported) }}</dd></div>
          <div>
            <dt>{{ $t('home.today.ownSolar') }} <InfoHint>{{ $t('home.today.ownSolarHint') }}</InfoHint></dt>
            <dd>{{ selfSufficiency == null ? '—' : fmt(selfSufficiency * 100, 0) + ' %' }}</dd>
          </div>
          <div><dt>{{ $t('home.today.cost') }}</dt><dd>{{ fmtMoney(cost) }}</dd></div>
          <div class="figures-wide" data-testid="saving-windows">
            <dt class="saving-head">
              {{ $t('home.today.saved') }}
              <RouterLink to="/savings" class="section-link">{{ $t('home.today.savingsLink') }}</RouterLink>
            </dt>
            <dd v-if="savingsWait" class="saving-wait" data-testid="saving-wait">{{ savingsWait }}</dd>
            <dd v-else class="saving-row">
              <span v-for="w in savings" :key="w.days" :data-testid="`saving-${w.days}d`">
                <span :class="['saving-value', toneClass(savingText(w).tone), { 'saving-words': savingText(w).tone == null }]">{{ savingText(w).text }}</span>
                <span class="link-row-sub">{{ windowName(w.days) }}</span>
              </span>
              <span v-if="!savings.length" class="text-muted-foreground text-sm">—</span>
            </dd>
            <dd v-if="open != null && openMeasured && Math.abs(open) >= 0.005" class="link-row-sub saving-open" data-testid="saving-open">
              {{ $t('home.today.open', { amount: fmtMoney(open, true) }) }}
            </dd>
          </div>
        </dl>
        <DetailsFold v-if="tariffs.length > 1" id="home.today">
        <div data-testid="today-tariffs">
          <p class="details-label">{{ $t('home.today.byTariff') }}</p>
          <table class="tariff-table">
            <tr v-for="t in tariffRows" :key="t.tariff_id">
              <th scope="row">
                {{ t.title }}
                <span v-if="t.sub" class="link-row-sub">{{ t.sub }}</span>
              </th>
              <td>{{ kwh(t.import_kwh) }}</td>
              <td>{{ fmtMoney(t.cost) }}</td>
            </tr>
          </table>
        </div>
        </DetailsFold>
      </section>

      <EnergyFlowsPanel class="area-flows" />
    </div>
  </div>
</template>

<style scoped>
.saving-open { margin: 4px 0 0; }
.saving-wait { margin: 0; font-size: 1rem; color: var(--muted-foreground); }
.saving-words { font-size: .95rem; color: var(--muted-foreground); }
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
.figures { grid-template-columns: 1fr 1fr; }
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
.steps .link-row-sub { display: block; white-space: normal; }
@media (max-width: 640px) { .steps li > .min-w-0 { flex-basis: calc(100% - 42px); } .steps li > .btn { margin-left: 42px; } .steps li { row-gap: 8px; } }
.step-mark { flex: none; display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; border-radius: 999px; background: var(--muted); color: var(--muted-foreground); font-weight: 650; font-size: .85rem; }
.step-mark.done { background: var(--success-soft); color: var(--success); }
</style>
