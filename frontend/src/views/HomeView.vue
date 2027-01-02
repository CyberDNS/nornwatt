<script setup lang="ts">
import type { PictureLine } from '../components/home/DayPicture.vue'
import type { ControllableDevice } from '../api'
import type { Step } from '../lib/dayPicture'
import { Check } from '@lucide/vue'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import DayPicture from '../components/home/DayPicture.vue'
import HomeSaving from '../components/home/HomeSaving.vue'
import ObservingBanner from '../components/ObservingBanner.vue'
import PowerChargeStatus from '../components/PowerChargeStatus.vue'
import SetupChecklist from '../components/SetupChecklist.vue'
import { useCarRows } from '../composables/useCarRows'
import { useCars } from '../composables/useCars'
import { useControllable } from '../composables/useControllable'
import { useDeviceRows } from '../composables/useDeviceRows'
import { injectStatus } from '../composables/useStatus'
import { t } from '../i18n'
import { isCar } from '../lib/comingNext'
import { stepsOf } from '../lib/dayPicture'
import { windowFrom } from '../lib/dayThreads'
import { deviceLink } from '../lib/deviceLinks'
import { fmt } from '../lib/format'
import { batterySoc } from '../lib/nowBar'
import { PURPOSE_ORDER } from '../lib/purposes'
import { colours } from '../stores/appearance'

// Home in two parts: what was saved (the last 30 days against the chosen
// baseline) and the next 24 hours as one picture — the price, the house and
// what covers it, the batteries together and a line per car and heating or
// cooling device.  Every line opens its device; the rest is on the pages the
// headings link to.
const status = injectStatus()
const { devices: controllable, now: planNow } = useControllable()
const { cars, chargers } = useCars()

// ── nothing configured yet: the first steps instead of empty charts ──
const configuration = computed(() => status.value?.configuration)
const firstStart = computed(() => configuration.value?.state === 'running' && configuration.value.devices === 0)
const homeAssistant = computed(() => configuration.value?.homeassistant ?? null)

const { rowsOf } = useDeviceRows(status, controllable)
const allRows = computed(() => PURPOSE_ORDER.flatMap(p => rowsOf(p)))
const { carRows, guest: guestCar } = useCarRows(status, cars, chargers, controllable)

const devices = computed(() => status.value?.devices ?? [])
const hasSolar = computed(() => devices.value.some(d => d.category === 'pv'))

// ── the batteries together: their power summed, one level by what they store ──
const batteries = computed(() => {
  const list = devices.value.filter(d => d.category === 'battery')
  if (!list.length) return null
  const soc = status.value ? batterySoc(status.value) : null
  const measured = list.filter(d => d.power_w != null)
  return {
    label: t('home.picture.batteries', {}, list.length),
    to: list.length === 1 ? deviceLink({ device_id: list[0].device_id, category: 'battery' }) : '/batteries',
    level: soc != null ? `${fmt(soc, 0)} %` : null,
    powerW: measured.length ? measured.reduce((a, d) => a + (d.power_w ?? 0), 0) : null,
  }
})

// ── a line per car and heating or cooling device ──
function planSteps(e: ControllableDevice | undefined) {
  const win = windowFrom(planNow.value.getTime())
  const rows = (e?.plan?.steps ?? []).map(s => ({ ...s, t: s.ts }))
  const steps: Step[] = stepsOf(rows, win, s => s.planned_kw ?? null)
  const levels: Step<string>[] = stepsOf(rows, win, s => (s.soc_pct != null
    ? `${fmt(s.soc_pct, 0)} %`
    : s.predicted_value != null ? `${fmt(s.predicted_value, 1)} ${e?.unit ?? ''}`.trim() : null))
  return { steps, levels }
}
const entryOf = (id: string) => controllable.value.find(c => c.vehicle_id === id) ?? controllable.value.find(c => c.device_id === id)

const lines = computed<PictureLine[]>(() => {
  const c = colours()
  const out: PictureLine[] = carRows.value.map(({ ev, row, to }) => {
    const e = entryOf(ev.vehicle_id)
    const away = !(ev.connected ?? e?.connected)
    return {
      id: ev.vehicle_id, label: row.label, to, kind: 'car', color: c.device(ev.vehicle_id, 'car'),
      level: row.socPct != null ? `${fmt(row.socPct, 0)} %` : null,
      powerW: row.active ? row.powerW : null,
      next: ev.force_charge ? row.goal : null,
      idle: away ? t('home.picture.next.notPluggedIn') : null,
      warning: row.warning, away, active: row.active, ...planSteps(e),
    }
  })
  // A car the plan has that /api/vehicles did not list (yet).
  for (const e of controllable.value.filter(isCar)) {
    const id = e.vehicle_id ?? e.device_id
    if (out.some(l => l.id === id)) continue
    const away = !e.connected
    out.push({
      id, label: e.label ?? id, to: deviceLink({ device_id: id, category: 'vehicle' }), kind: 'car', color: c.device(id, 'car'),
      level: e.soc_pct != null ? `${fmt(e.soc_pct, 0)} %` : null, powerW: null, next: null,
      idle: away ? t('home.picture.next.notPluggedIn') : null, warning: null, away, active: false, ...planSteps(e),
    })
  }
  for (const e of controllable.value.filter(d => d.category === 'thermal_load' && !isCar(d))) {
    const live = allRows.value.find(r => r.row.id === e.device_id)
    const row = live?.row
    const value = row?.value ?? (e.current_value != null ? `${fmt(e.current_value, 1)} ${e.unit ?? ''}`.trim() : null)
    out.push({
      id: e.device_id, label: row?.label ?? e.label ?? e.device_id, to: live?.to ?? deviceLink({ device_id: e.device_id, category: e.category }),
      kind: e.direction === 'reduces' ? 'cooling' : 'heating', color: c.device(e.device_id, 'heating'),
      level: value, powerW: row?.active ? row.powerW : null, next: null, warning: null, away: false,
      active: !!row?.active, ...planSteps(e),
    })
  }
  // A guest car has its own line while it is plugged in; the plan does not control it.
  const g = guestCar.value
  if (g?.plugged) {
    out.push({
      id: 'guest', label: g.row.label, to: '/cars', kind: 'guest', color: c.device('guest', 'car'), level: null,
      powerW: g.row.active ? g.row.powerW : null, next: g.row.badges.find(b => b.icon === 'plug')?.text ?? null,
      warning: null, away: false, active: g.row.active, steps: [], levels: [],
    })
  }
  return out
})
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
    <SetupChecklist />
    <ObservingBanner />
    <div v-if="status?.power_charges" id="power-charges">
      <PowerChargeStatus :pc="status.power_charges" />
    </div>
    <div class="home-flow">
      <section class="home-section" aria-labelledby="home-saving" data-testid="home-savings">
        <div class="head">
          <h2 id="home-saving">{{ $t('home.saving.title') }}</h2>
          <RouterLink to="/savings" class="section-link" data-testid="home-savings-link">{{ $t('home.saving.all') }}</RouterLink>
        </div>
        <HomeSaving />
      </section>

      <section class="home-section" aria-labelledby="home-next" data-testid="home-next">
        <div class="head">
          <h2 id="home-next">{{ $t('home.picture.title') }}</h2>
          <RouterLink to="/plan" class="section-link" data-testid="home-plan-link">{{ $t('home.picture.plan') }}</RouterLink>
        </div>
        <DayPicture :lines="lines" :batteries="batteries" :has-solar="hasSolar" :now="planNow" />
      </section>
    </div>
  </div>
</template>

<style scoped>
/* One quiet column: the two parts are separated by space, not by cards. */
.home-flow { display: grid; gap: 30px; max-width: 980px; padding: 4px 2px 20px; }
.home-flow > * { min-width: 0; }
.home-section h2 { font-size: 1.05rem; font-weight: 650; margin: 0; }
.head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 10px; }
.head .section-link { margin-left: 0; }
#power-charges { margin-bottom: 16px; }
.welcome { display: flex; flex-direction: column; gap: 12px; max-width: 760px; }
.steps { display: flex; flex-direction: column; gap: 0; margin-top: 4px; }
.steps li { display: flex; align-items: center; gap: 14px; padding: 12px 0; border-top: 1px solid var(--border); flex-wrap: wrap; }
.steps .link-row-sub { display: block; white-space: normal; }
@media (max-width: 640px) { .steps li > .min-w-0 { flex-basis: calc(100% - 42px); } .steps li > .btn { margin-left: 42px; } .steps li { row-gap: 8px; } }
.step-mark { flex: none; display: inline-flex; align-items: center; justify-content: center; width: 28px; height: 28px; border-radius: 999px; background: var(--muted); color: var(--muted-foreground); font-weight: 650; font-size: .85rem; }
.step-mark.done { background: var(--success-soft); color: var(--success); }
</style>
