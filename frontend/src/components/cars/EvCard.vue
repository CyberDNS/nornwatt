<script setup lang="ts">
import type { Charger, EvDay, EvWeeklyTarget, Vehicle } from '../../api'
import { ref, computed } from 'vue'
import {
  fetchEvPlan, saveEvWeeklyPlan, setEvDayOverride, clearEvDayOverride,
  disableChargepoint, enableChargepoint, readableError,
} from '../../api'
import { useCarAction } from '../../composables/useCarAction'
import ChargeNow from './ChargeNow.vue'
import InfoHint from '../InfoHint.vue'
import ChargerSelect from './ChargerSelect.vue'
import EvDayEditor from './EvDayEditor.vue'
import EvDayStrip, { dayLabel } from './EvDayStrip.vue'
import EvWeeklyPlanEditor from './EvWeeklyPlanEditor.vue'
import { fmt, fmtDateTime, fmtDayTime, fmtDistance, fmtHhmm } from '../../lib/format'
import { t } from '../../i18n'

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
    return t('cars.ev.noHabits')
  }
  const trips = journey.trips ?? []
  const kwh = trips.reduce((sum, trip) => sum + trip.use_kwh, 0)
  const targets = (journey.targets ?? []).length
  const tripText = trips.length
    ? t('cars.ev.journeyTrips', { n: fmt(trips.length), kwh: fmt(kwh) }, trips.length) : ''
  const targetText = targets ? t('cars.ev.journeyTargets', { n: fmt(targets) }, targets) : ''
  const what = tripText && targetText
    ? t('cars.ev.journeyBoth', { trips: tripText, targets: targetText })
    : tripText || targetText
  return t('cars.ev.journeyTitle', { what, reserve: fmt(journey.reserve_soc_pct) })
})

// The car reports its SoC every 15–60 min; in between it is estimated
// from the charger's energy.
const socTitle = computed(() => {
  const at = props.ev.soc_reported_at
  if (props.ev.soc_reported_pct == null || !at) return t('cars.ev.socReported')
  const when = fmtDateTime(at)
  return props.ev.soc_estimated
    ? t('cars.ev.socEstimated', { soc: fmt(props.ev.soc_reported_pct), when })
    : t('cars.ev.socReportedAt', { when })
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
      <span v-if="forceActive" class="pill pill-warn">{{ $t('cars.ev.forceCharging') }}</span>
    </div>

    <!-- Charger: where it charges (the last selection wins) -->
    <ChargerSelect v-if="chargers.length" :who="ev.vehicle_id" :status="ev.charger_status"
                   :chargers="chargers" @refresh="$emit('refresh')" />
    <span v-else-if="!ev.charger_id" class="ev-where">{{ $t('cars.ev.away') }}</span>

    <!-- SoC bar -->
    <div class="ev-soc-row">
      <span class="ev-soc-num" :title="socTitle">
        {{ ev.soc_pct != null ? fmt(ev.soc_pct) + '%' : '—' }}<span v-if="ev.soc_estimated" class="ev-soc-est">{{ $t('cars.ev.estimated') }}</span>
      </span>
      <InfoHint v-if="ev.soc_estimated" class="ev-soc-hint">{{ socTitle }}</InfoHint>
      <div class="ev-soc-bar">
        <div v-if="ev.soc_pct != null" class="ev-soc-fill"
          :style="{ width: Math.min(ev.soc_pct, 100) + '%', background: socColor }">
        </div>
      </div>
      <span v-if="ev.range_km != null" class="ev-soc-range" :title="$t('cars.ev.rangeTitle')">
        {{ fmtDistance(ev.range_km) }}
      </span>
      <span class="ev-soc-limit">{{ $t('cars.ev.limit', { pct: fmt(ev.charge_limit_soc_pct) }) }}</span>
    </div>

    <!-- Active goal summary -->
    <div class="ev-goal">
      <template v-if="forceActive">
        <i18n-t keypath="cars.ev.forceGoal" scope="global">
          <template #pct><strong>{{ fmt(ev.force_charge?.target_soc_pct) }}%</strong></template>
        </i18n-t>{{ ' ' }}
      </template>
      <template v-else-if="!ev.charger_id">
        <template v-if="nextTarget">
          <i18n-t keypath="cars.ev.nextTarget" scope="global">
            <template #pct><strong>{{ fmt(nextTarget.target_soc_pct) }}%</strong></template>
            <template #when><strong>{{ dayLabel(nextTarget.date) }}, {{ fmtHhmm(nextTarget.target_by) }}</strong></template>
          </i18n-t>
        </template>
        <template v-else>{{ $t('cars.ev.noTarget') }}</template>
        <span v-if="expected" class="ev-where" data-testid="ev-expected">
          {{ expected.probability != null
            ? $t('cars.ev.expectedLikely', { from: fmtDeadline(expected.from), soc: fmt(expected.soc_pct), likely: fmt(expected.probability * 100) })
            : $t('cars.ev.expectedAssumed', { from: fmtDeadline(expected.from), soc: fmt(expected.soc_pct) }) }}
        </span>
        <span v-else class="ev-where">{{ $t('cars.ev.chargesWhenPlugged') }}</span>
      </template>
      <template v-else-if="ev.goal">
        <i18n-t keypath="cars.ev.goal" scope="global">
          <template #pct><strong>{{ fmt(ev.goal.target_soc_pct) }}%</strong></template>
          <template #when><strong>{{ fmtDeadline(ev.goal.target_by) }}</strong></template>
        </i18n-t>
        <span v-if="ev.habits?.ahead" class="ev-where" data-testid="ev-ahead">
          {{ $t('cars.ev.ahead', { soc: fmt(ev.habits.ahead.soc_pct) }) }}
        </span>
        <span v-else-if="ev.habits?.journey" class="ev-where" data-testid="ev-journey">
          {{ $t('cars.ev.journeyPlanned') }}
        </span>
        <InfoHint v-if="ev.habits?.ahead || ev.habits?.journey">{{ journeyTitle }}</InfoHint>
      </template>
      <template v-else>{{ $t('cars.ev.noGoal') }}</template>
      <span v-if="ev.disabled" class="pill pill-off">{{ $t('cars.ev.disabled') }}</span>
    </div>

    <slot name="above-days" />
    <EvDayStrip :days="ev.next_days ?? []" :editing="editDay?.date" :disabled="busy" @pick="openDayEditor" />

    <EvDayEditor v-if="editDay" :key="editDay.date" :day="editDay" :limit-pct="ev.charge_limit_soc_pct" :busy="busy"
                 @save="onSaveDay" @skip="onSkipDay" @revert="onRevertDay" />

    <!-- Actions -->
    <div class="ev-actions">
      <ChargeNow :ev="ev" @refresh="$emit('refresh')" />
      <button class="btn btn-neutral" :disabled="busy" @click="toggleWeekly">
        {{ weekly ? '▾' : '▸' }} {{ $t('cars.ev.weeklyPlan') }}
      </button>
      <span class="ev-actions-spacer"></span>
      <button v-if="ev.disabled" class="btn btn-success btn-icon" :disabled="busy"
        :title="$t('cars.ev.enable')" @click="onEnable">⏻</button>
      <button v-else class="btn btn-neutral btn-icon" :disabled="busy"
        :title="$t('cars.ev.disable')" @click="onDisable">⏻</button>
    </div>

    <EvWeeklyPlanEditor v-if="weekly" :weekly="weekly" :busy="busy" @save="onSaveWeekly" />

    <div v-if="errMsg" class="ev-error">{{ errMsg }}</div>
  </div>
</template>
