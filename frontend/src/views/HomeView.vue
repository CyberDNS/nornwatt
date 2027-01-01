<script setup lang="ts">
import type { ThreadLine } from '../components/home/DayThreads.vue'
import type { GroupKey } from '../lib/colors'
import type { SavingWindow } from '../composables/useToday'
import { Check } from '@lucide/vue'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import AnswerLine from '../components/AnswerLine.vue'
import DetailsFold from '../components/DetailsFold.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import EnergyFlowsPanel from '../components/EnergyFlowsPanel.vue'
import DayThreads from '../components/home/DayThreads.vue'
import NowBalance from '../components/home/NowBalance.vue'
import InfoHint from '../components/InfoHint.vue'
import ObservingBanner from '../components/ObservingBanner.vue'
import PowerChargeStatus from '../components/PowerChargeStatus.vue'
import SetupChecklist from '../components/SetupChecklist.vue'
import { useAnswer } from '../composables/useAnswer'
import { useCarRows } from '../composables/useCarRows'
import { useCars } from '../composables/useCars'
import { useControllable } from '../composables/useControllable'
import { useDeviceRows } from '../composables/useDeviceRows'
import { usePowerFlow } from '../composables/usePowerFlow'
import { injectStatus } from '../composables/useStatus'
import { tariffRow, useToday } from '../composables/useToday'
import { t } from '../i18n'
import { comingNext, isCar } from '../lib/comingNext'
import { planRuns, windowFrom } from '../lib/dayThreads'
import { deviceLink } from '../lib/deviceLinks'
import { expectedNote } from '../lib/expected'
import { fmt, fmtPower, fmtWhen } from '../lib/format'
import { fmtMoney } from '../lib/money'
import { PURPOSE_ICONS, PURPOSE_ORDER } from '../lib/purposes'
import { measuredWords, toneClass, waitWords, windowName } from '../lib/savings'
import { colours } from '../stores/appearance'

// Home: is everything all right now, and what comes next?  Where the power
// comes from and goes to right now (two bars), the next 24 hours as the price
// with one line per device the plan controls, what else draws power, today
// in four figures, and the rest under Details.  Every line opens its device.
const status = injectStatus()
const { tiles, categories } = usePowerFlow(status)
const { energy, tariffs, cost, savings, open, openMeasured, selfSufficiency, loaded: todayLoaded } = useToday()
const { devices: controllable, loaded: planLoaded, now: planNow } = useControllable()
const { cars, chargers } = useCars()

// ── nothing configured yet: the first steps instead of empty charts ──
const configuration = computed(() => status.value?.configuration)
const firstStart = computed(() => configuration.value?.state === 'running' && configuration.value.devices === 0)
const homeAssistant = computed(() => configuration.value?.homeassistant ?? null)

// ── in short: what happens next (and "All fine" when the banner has nothing to say) ──
const answer = useAnswer(() => ({
  devices: configuration.value?.devices ?? 1,
  next: comingNext(controllable.value, planNow.value, 24, 1).items[0] ?? null,
  loaded: planLoaded.value,
  now: planNow.value,
}))

// ── the devices as rows (what they do now) ──
const { rowsOf } = useDeviceRows(status, controllable)
const allRows = computed(() => PURPOSE_ORDER.flatMap(p => rowsOf(p)))
const { carRows, guest: guestCar } = useCarRows(status, cars, chargers, controllable)

// ── the next 24 hours: a line per device the plan controls ──
const ORDER: Record<string, number> = { battery: 0, vehicle: 1, thermal_load: 2 }
const GROUP: Record<string, GroupKey> = { battery: 'battery', vehicle: 'car', thermal_load: 'heating' }
const ICON: Record<string, string> = { battery: 'storage', vehicle: 'mobility', thermal_load: 'heating_cooling' }
const level = (soc: number | null | undefined, value: string | null | undefined) =>
  (soc != null ? `${fmt(soc, 0)} %` : value ?? null)

const lines = computed<ThreadLine[]>(() => {
  const c = colours()
  const now = planNow.value
  const win = windowFrom(now.getTime())
  const entries = [...controllable.value].sort((a, b) => (ORDER[a.category] ?? 3) - (ORDER[b.category] ?? 3))
  const out: ThreadLine[] = entries.map((e) => {
    const car = isCar(e)
    const category = car ? 'vehicle' : e.category
    const carRow = car ? carRows.value.find(r => r.ev.vehicle_id === (e.vehicle_id ?? e.device_id)) : undefined
    const live = car ? undefined : allRows.value.find(r => r.row.id === e.device_id)
    const row = carRow?.row ?? live?.row
    const away = car && !(carRow?.ev.connected ?? e.connected)
    const maxKw = e.max_charge_kw ?? e.rated_power_kw ?? null
    const runs = planRuns(e.plan?.steps ?? [], win, { maxKw, expected: away })
    const lvl = level(row?.socPct ?? e.soc_pct, row?.value ?? (e.current_value != null ? `${fmt(e.current_value, 1)} ${e.unit ?? ''}`.trim() : null))
    const active = !!row?.active
    const back = e.expected?.from ?? e.not_expected?.back ?? null
    const note = !car ? null
      : away ? (back ? t('home.next.back', { at: fmtWhen(back, now) }) : t('home.next.notPluggedIn'))
        : row?.goal ?? null
    const place = car && !away ? row?.badges.find(b => b.icon === 'plug')?.text ?? null : null
    const warning = row?.warning ?? null
    const firstRun = runs[0]
    const next = away
      ? expectedNote(e.expected, e.not_expected, now) ?? t('home.next.notPluggedIn')
      : row?.next ?? (firstRun ? null : t('home.next.nothingPlanned'))
    const label = row?.label ?? e.label ?? e.device_id
    return {
      id: car ? (e.vehicle_id ?? e.device_id) : e.device_id,
      label,
      to: carRow?.to ?? live?.to ?? deviceLink({ device_id: e.vehicle_id ?? e.device_id, category }),
      icon: PURPOSE_ICONS[ICON[category] ?? 'appliance'],
      color: c.device(car ? (e.vehicle_id ?? e.device_id) : e.device_id, GROUP[category] ?? 'appliance'),
      level: lvl,
      powerW: active && row ? row.powerW : null,
      place,
      note,
      warning,
      away,
      active,
      runs,
      aria: [label, lvl, place, note, warning, next].filter(Boolean).join(', '),
    }
  })
  // A guest car has its own line while it is plugged in; the plan does not control it.
  const g = guestCar.value
  if (g?.plugged) {
    out.push({
      id: 'guest', label: g.row.label, to: '/cars', icon: PURPOSE_ICONS.mobility, color: c.device('guest', 'car'),
      level: null, powerW: g.row.active ? g.row.powerW : null, place: g.row.badges.find(b => b.icon === 'plug')?.text ?? null, note: null, warning: null,
      away: false, active: g.row.active, runs: [],
      aria: [g.row.label, g.row.badges.map(b => b.text).join(', ')].join(', '),
    })
  }
  return out
})

// ── also running: what draws power without being planned, the largest first ──
const ALSO_SHOWN = 6
const planned = computed(() => new Set(controllable.value.map(e => e.device_id)))
const alsoAll = computed(() => allRows.value
  .filter(r => !['generation', 'storage', 'metering'].includes(r.device.purpose ?? '') && r.device.category !== 'charger'
    && r.device.category !== 'pv' && r.device.category !== 'battery' && r.device.category !== 'meter'
    && !(r.device.category === 'switch' && (r.device.controls?.length ?? 0) > 0)
    && !planned.value.has(r.device.device_id) && r.row.powerW > 5)
  .sort((a, b) => b.row.powerW - a.row.powerW))
const also = computed(() => alsoAll.value.slice(0, ALSO_SHOWN))
const alsoMore = computed(() => alsoAll.value.length - also.value.length)

// ── today in figures ──
const hasSolar = computed(() => categories.value.has('pv'))
const notMeasured = computed(() => todayLoaded.value && energy.value == null)
const kwh = (v: number | null | undefined) => (v == null ? (notMeasured.value ? t('savings.figure.notMeasured') : '—') : `${fmt(v, v < 10 ? 2 : 1)} kWh`)
const ownSolar = computed(() => (selfSufficiency.value == null
  ? (notMeasured.value ? t('savings.figure.notMeasured') : '—')
  : `${fmt(selfSufficiency.value * 100, 0)} %`))
const costText = computed(() => (cost.value == null && notMeasured.value ? t('savings.figure.notMeasured') : fmtMoney(cost.value)))
/** A saved figure, or that nothing is measured behind it yet. */
const savingText = (w: SavingWindow) => measuredWords(w.saving, w.state, w.since)
const today = computed(() => savings.value.find(w => w.days === 1) ?? null)
const later = computed(() => savings.value.filter(w => w.days !== 1))
/** While no window has a measured result, one line says so instead of two. */
const laterWait = computed(() => waitWords(later.value.map(w => ({ saved: w.saving, state: w.state, since: w.since }))))
const tariffRows = computed(() => tariffs.value.map(tr => ({ ...tr, ...tariffRow(tr) })))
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
    <div class="home-flow">
      <section class="home-section" :aria-label="$t('home.now.aria')" data-testid="home-now">
        <NowBalance v-if="tiles.length" :tiles="tiles" />
        <p v-else class="empty-note">{{ $t('home.now.waiting') }}</p>
        <div v-if="status?.power_charges" id="power-charges" class="mt-3">
          <PowerChargeStatus :pc="status.power_charges" />
        </div>
      </section>

      <section class="home-section" :aria-labelledby="'home-next'" data-testid="home-next">
        <div class="head">
          <h2 id="home-next">{{ $t('home.next.title') }}</h2>
          <RouterLink to="/plan" class="section-link">{{ $t('home.next.plan') }}</RouterLink>
        </div>
        <DayThreads :lines="lines" :now="planNow" />
      </section>

      <section class="home-section" aria-labelledby="home-also" data-testid="home-also">
        <div class="head">
          <h2 id="home-also">{{ $t('home.also.title') }}</h2>
          <RouterLink to="/devices" class="section-link">{{ $t('home.now.allDevices') }}</RouterLink>
        </div>
        <ul v-if="also.length" class="also">
          <li v-for="a in also" :key="a.row.id" data-testid="also-item">
            <RouterLink :to="a.to">
              <span class="also-name">{{ a.row.label }}</span>
              <strong>{{ a.row.estimated ? '≈ ' : '' }}{{ fmtPower(a.row.powerW) }}</strong>
            </RouterLink>
          </li>
        </ul>
        <p v-else class="empty-note" data-testid="also-none">{{ $t('home.also.none') }}</p>
        <p v-if="alsoMore > 0" class="link-row-sub also-more">{{ $t('home.also.more', { n: fmt(alsoMore) }, alsoMore) }}</p>
      </section>

      <section class="home-section" aria-labelledby="home-today" data-testid="today-figures">
        <div class="head">
          <h2 id="home-today">{{ $t('home.today.title') }}</h2>
          <RouterLink to="/savings" class="section-link">{{ $t('home.today.savingsLink') }}</RouterLink>
        </div>
        <dl class="today">
          <div v-if="hasSolar" data-testid="today-solar">
            <dd :class="{ words: notMeasured }">{{ kwh(energy?.solar) }}</dd><dt>{{ $t('home.today.solar') }}</dt>
          </div>
          <div v-if="hasSolar" data-testid="today-own-solar">
            <dd :class="{ words: notMeasured }">{{ ownSolar }}</dd>
            <dt>{{ $t('home.today.ownSolar') }} <InfoHint>{{ $t('home.today.ownSolarHint') }}</InfoHint></dt>
          </div>
          <div data-testid="today-cost">
            <dd :class="{ words: notMeasured }">{{ costText }}</dd><dt>{{ $t('home.today.cost') }}</dt>
          </div>
          <div data-testid="saving-1d">
            <dd :class="[today ? toneClass(savingText(today).tone) : '', { words: !today || savingText(today).tone == null }]">
              {{ today ? savingText(today).text : '—' }}
            </dd>
            <dt>{{ $t('home.today.saved') }}</dt>
          </div>
        </dl>
      </section>

      <DetailsFold id="home.details">
        <div class="details-stack" data-testid="home-details">
          <dl class="key-figures" data-testid="details-figures">
            <div><dt>{{ $t('home.today.used') }}</dt><dd>{{ kwh(energy?.used) }}</dd></div>
            <div><dt>{{ $t('home.today.fromGrid') }}</dt><dd>{{ kwh(energy?.imported) }}</dd></div>
            <div><dt>{{ $t('home.today.toGrid') }}</dt><dd>{{ kwh(energy?.exported) }}</dd></div>
          </dl>
          <div data-testid="saving-windows">
            <p class="details-label">{{ $t('home.today.savedEarlier') }}</p>
            <p v-if="laterWait" class="saving-wait" data-testid="saving-wait">{{ laterWait }}</p>
            <dl v-else class="key-figures">
              <div v-for="w in later" :key="w.days" :data-testid="`saving-${w.days}d`">
                <dt>{{ windowName(w.days) }}</dt>
                <dd :class="[toneClass(savingText(w).tone), { words: savingText(w).tone == null }]">{{ savingText(w).text }}</dd>
              </div>
            </dl>
            <p v-if="open != null && openMeasured && Math.abs(open) >= 0.005" class="link-row-sub saving-open" data-testid="saving-open">
              {{ $t('home.today.open', { amount: fmtMoney(open, true) }) }}
            </p>
          </div>
          <div v-if="tariffs.length > 1" data-testid="today-tariffs">
            <p class="details-label">{{ $t('home.today.byTariff') }}</p>
            <table class="tariff-table">
              <tr v-for="tr in tariffRows" :key="tr.tariff_id">
                <th scope="row">
                  {{ tr.title }}
                  <span v-if="tr.sub" class="link-row-sub">{{ tr.sub }}</span>
                </th>
                <td>{{ kwh(tr.import_kwh) }}</td>
                <td>{{ fmtMoney(tr.cost) }}</td>
              </tr>
            </table>
          </div>
          <DeviceTimeline house>
            <template #title>
              <h2>{{ $t('home.house.title') }}</h2>
            </template>
          </DeviceTimeline>
          <EnergyFlowsPanel />
        </div>
      </DetailsFold>
    </div>
  </div>
</template>

<style scoped>
/* One quiet column: the sections are separated by space, not by cards. */
.home-flow { display: grid; gap: 28px; max-width: 980px; padding: 4px 2px 20px; }
.home-flow > * { min-width: 0; }
.home-section h2 { font-size: 1.05rem; font-weight: 650; margin: 0; }
.head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 10px; }
.head .section-link { margin-left: 0; }
.also { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 0 24px; list-style: none; margin: 0; padding: 0; }
.also a { display: flex; justify-content: space-between; align-items: center; gap: 8px; min-height: 40px; color: inherit; }
.also a:hover .also-name { text-decoration: underline; }
.also-name { overflow-wrap: anywhere; }
.also strong { font-weight: 650; font-variant-numeric: tabular-nums; white-space: nowrap; }
.also-more { margin: 4px 0 0; white-space: normal; }
.today { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 14px 20px; max-width: 720px; margin: 0; }
.today > div { display: flex; flex-direction: column; }
.today dd { margin: 0; font-size: 1.15rem; font-weight: 650; letter-spacing: -.01em; font-variant-numeric: tabular-nums; }
.today dt { color: var(--muted-foreground); font-size: .84rem; }
.words { font-size: .95rem !important; font-weight: 500 !important; color: var(--muted-foreground); }
.details-stack { display: grid; gap: 18px; }
.details-stack :deep(.device-timeline) { margin-bottom: 0; }
.saving-open { margin: 6px 0 0; white-space: normal; }
.saving-wait { margin: 0; color: var(--muted-foreground); }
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
