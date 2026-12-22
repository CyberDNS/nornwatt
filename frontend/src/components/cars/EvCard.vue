<script setup lang="ts">
import type { Charger, EvDay, EvWeeklyTarget, Vehicle } from '../../api'
import { ref, computed } from 'vue'
import {
  fetchEvPlan, saveEvWeeklyPlan, setEvDayOverride, clearEvDayOverride,
  disableChargepoint, enableChargepoint, readableError,
} from '../../api'
import { useCarAction } from '../../composables/useCarAction'
import ChargeNow from './ChargeNow.vue'
import ChargerSelect from './ChargerSelect.vue'
import EvDayEditor from './EvDayEditor.vue'
import EvDayStrip, { dayLabel } from './EvDayStrip.vue'
import EvWeeklyPlanEditor from './EvWeeklyPlanEditor.vue'
import { fmt, fmtDateTime, fmtDayTime, fmtDistance, fmtHhmm } from '../../lib/format'

// A car: where it charges, its charge level, its goal, its next days
// (EvDayStrip, a day's own target in EvDayEditor), charging now and the
// weekly plan (EvWeeklyPlanEditor).  Every change is sent at once.
const props = withDefaults(defineProps<{
  ev: Vehicle
  /** /api/chargers: the options of the charger selector (none: no selector). */
  chargers?: Charger[]
}>(), { chargers: () => [] })
const emit = defineEmits<{ refresh: [] }>()

const fmtDeadline = (iso: string | null | undefined) => (iso ? fmtDayTime(iso) : null)

// Each change marks the plan as being worked out again and refreshes.
const { busy, errMsg, run: withBusy } = useCarAction(() => emit('refresh'))

/** The day being edited (a chip of the strip was clicked). */
const editDay = ref<EvDay | null>(null)
/** The weekly plan while its editor is open. */
const weekly = ref<EvWeeklyTarget[] | null>(null)

const forceActive = computed(() => props.ev.force_charge != null)

// An away car's next target (the first day ahead with one).
const nextTarget = computed(() => (props.ev.next_days ?? []).find(
  d => !d.passed && d.source !== 'skip' && d.target_soc_pct != null) ?? null)

// What the plan counts on after the next target (the car's journey).
// Away: the session the plan expects (also without learned habits).
const expected = computed(() => props.ev.expected ?? props.ev.habits?.expected ?? null)
const journeyTitle = computed(() => {
  const journey = props.ev.habits?.journey
  if (!journey) {
    return 'The learned driving habits: the plan may charge ahead for the next days when that is cheaper.'
  }
  const trips = journey.trips ?? []
  const kwh = trips.reduce((sum, t) => sum + t.use_kwh, 0)
  const targets = (journey.targets ?? []).length
  const parts: string[] = []
  if (trips.length) {
    parts.push(`${trips.length} expected ${trips.length === 1 ? 'trip' : 'trips'} using ${fmt(kwh)} kWh (the learned driving habits)`)
  }
  if (targets) parts.push(`${targets} later ${targets === 1 ? 'target' : 'targets'}`)
  return `The plan follows the car over the next days: ${parts.join(' and ')}. `
    + 'It charges where that is cheapest over all of them, also ahead of the next target, '
    + `and so that the car comes home with ${fmt(journey.reserve_soc_pct)}% left.`
})

// The car reports its SoC every 15–60 min; in between it is estimated
// from the charger's energy.
const socTitle = computed(() => {
  const at = props.ev.soc_reported_at
  if (props.ev.soc_reported_pct == null || !at) return 'SoC reported by the vehicle'
  const when = fmtDateTime(at)
  return props.ev.soc_estimated
    ? `Estimated: the car reported ${fmt(props.ev.soc_reported_pct)}% at ${when}, plus the energy charged since`
    : `Reported by the vehicle at ${when}`
})

const socColor = computed(() => {
  const soc = props.ev.soc_pct
  if (soc == null) return 'var(--primary)'
  const target = props.ev.goal?.target_soc_pct ?? props.ev.charge_limit_soc_pct
  if (target != null && soc >= target) return 'var(--success)'
  if (soc < 30)      return 'var(--danger)'
  return 'var(--primary)'
})

// ── Next-7-days strip ────────────────────────────────────────────
function openDayEditor(day: EvDay) {
  editDay.value = editDay.value?.date === day.date ? null : day
}
/** Sends a change of the day being edited, then closes its editor. */
const changeDay = (change: (date: string) => Promise<unknown>) => withBusy(async () => {
  if (!editDay.value) return
  await change(editDay.value.date)
  editDay.value = null
})
const onSkipDay = () => changeDay(date => setEvDayOverride(props.ev.vehicle_id, date, { skip: true }))
const onSaveDay = (target: { target_soc_pct: number, target_by: string }) =>
  changeDay(date => setEvDayOverride(props.ev.vehicle_id, date, { skip: false, ...target }))
const onRevertDay = () => changeDay(date => clearEvDayOverride(props.ev.vehicle_id, date))

// ── Weekly plan editor ───────────────────────────────────────────
async function toggleWeekly() {
  if (weekly.value) { weekly.value = null; return }
  busy.value = true
  errMsg.value = null
  try {
    weekly.value = (await fetchEvPlan(props.ev.vehicle_id)).weekly
  } catch (e) {
    errMsg.value = readableError(e)
  } finally {
    busy.value = false
  }
}

const onSaveWeekly = (rows: EvWeeklyTarget[]) => withBusy(async () => {
  await saveEvWeeklyPlan(props.ev.vehicle_id, rows)
  weekly.value = null
})

const onDisable = () => withBusy(() => disableChargepoint(props.ev.vehicle_id))
const onEnable  = () => withBusy(() => enableChargepoint(props.ev.vehicle_id))
</script>

<template>
  <div class="ev-card">

    <!-- Header: the car, and in one quiet line where it is -->
    <div class="ev-card-header">
      <span class="ev-label">{{ ev.label }}</span>
      <span v-if="forceActive" class="pill pill-warn">⚡ force charging</span>
    </div>

    <!-- Charger: where it charges (the last selection wins) -->
    <ChargerSelect v-if="chargers.length" :who="ev.vehicle_id" :status="ev.charger_status"
                   :chargers="chargers" @refresh="$emit('refresh')" />
    <span v-else-if="!ev.charger_id" class="ev-where">away</span>

    <!-- SoC bar -->
    <div class="ev-soc-row">
      <span class="ev-soc-num" :title="socTitle">
        {{ ev.soc_pct != null ? fmt(ev.soc_pct) + '%' : '—' }}<span v-if="ev.soc_estimated" class="ev-soc-est">est.</span>
      </span>
      <div class="ev-soc-bar">
        <div v-if="ev.soc_pct != null" class="ev-soc-fill"
          :style="{ width: Math.min(ev.soc_pct, 100) + '%', background: socColor }">
        </div>
      </div>
      <span v-if="ev.range_km != null" class="ev-soc-range" title="Range reported by the vehicle">
        {{ fmtDistance(ev.range_km) }}
      </span>
      <span class="ev-soc-limit">limit {{ fmt(ev.charge_limit_soc_pct) }}%</span>
    </div>

    <!-- Active goal summary -->
    <div class="ev-goal">
      <template v-if="forceActive">
        Force charging to <strong>{{ fmt(ev.force_charge?.target_soc_pct) }}%</strong> at full speed
      </template>
      <template v-else-if="!ev.charger_id">
        <template v-if="nextTarget">
          Next <strong>{{ fmt(nextTarget.target_soc_pct) }}%</strong>
          by <strong>{{ dayLabel(nextTarget.date) }}, {{ fmtHhmm(nextTarget.target_by) }}</strong>
        </template>
        <template v-else>No target this week</template>
        <span v-if="expected" class="ev-where" data-testid="ev-expected">
          · expected plugged in {{ fmtDeadline(expected.from) }} with ~{{ fmt(expected.soc_pct) }}%<template
            v-if="expected.probability != null">, {{ fmt(expected.probability * 100) }}% likely</template><template
            v-else> (assumed)</template>: planned
        </span>
        <span v-else class="ev-where">· charges when plugged in</span>
      </template>
      <template v-else-if="ev.goal">
        Target <strong>{{ fmt(ev.goal.target_soc_pct) }}%</strong>
        by <strong>{{ fmtDeadline(ev.goal.target_by) }}</strong>
        <span v-if="ev.habits?.ahead" class="ev-where" data-testid="ev-ahead" :title="journeyTitle">
          · up to {{ fmt(ev.habits.ahead.soc_pct) }}% when cheaper than on the next days
        </span>
        <span v-else-if="ev.habits?.journey" class="ev-where" data-testid="ev-journey" :title="journeyTitle">
          · the next days are planned too
        </span>
      </template>
      <template v-else>No active goal — PV-only charging</template>
      <span v-if="ev.disabled" class="pill pill-off">disabled</span>
    </div>

    <slot name="above-days" />
    <EvDayStrip :days="ev.next_days ?? []" :editing="editDay?.date" :disabled="busy" @pick="openDayEditor" />

    <EvDayEditor v-if="editDay" :key="editDay.date" :day="editDay" :limit-pct="ev.charge_limit_soc_pct" :busy="busy"
                 @save="onSaveDay" @skip="onSkipDay" @revert="onRevertDay" />

    <!-- Actions -->
    <div class="ev-actions">
      <ChargeNow :ev="ev" @refresh="$emit('refresh')" />
      <button class="btn btn-neutral" :disabled="busy" @click="toggleWeekly">
        {{ weekly ? '▾' : '▸' }} Weekly plan
      </button>
      <span class="ev-actions-spacer"></span>
      <button v-if="ev.disabled" class="btn btn-success btn-icon" :disabled="busy"
        title="Enable chargepoint" @click="onEnable">⏻</button>
      <button v-else class="btn btn-neutral btn-icon" :disabled="busy"
        title="Disable chargepoint — hands control back to the wallbox" @click="onDisable">⏻</button>
    </div>

    <EvWeeklyPlanEditor v-if="weekly" :weekly="weekly" :busy="busy" @save="onSaveWeekly" />

    <div v-if="errMsg" class="ev-error">{{ errMsg }}</div>
  </div>
</template>
