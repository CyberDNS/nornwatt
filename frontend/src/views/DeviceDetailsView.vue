<script setup lang="ts">
import type { ExecutionSlot, LearnedItem } from '../api'
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { fetchExecution, fetchLearned } from '../api'
import LearnedModel from '../components/learned/LearnedModel.vue'
import LedgerBasis from '../components/devices/LedgerBasis.vue'
import InfoHint from '../components/InfoHint.vue'
import RangeButtons from '../components/RangeButtons.vue'
import ReasonFold from '../components/ReasonFold.vue'
import { Eye, TriangleAlert } from '@lucide/vue'
import { useControllable } from '../composables/useControllable'
import { usePageTitle } from '../composables/usePageTitle'
import { injectRefresh, injectStatus } from '../composables/useStatus'
import { backendText } from '../i18n/backend'
import { t } from '../i18n'
import { FOLLOW_W, followed, followStats, followSummary, reasonLead, reasonSpans } from '../lib/deviceDetails'
import { modeName } from '../lib/deviceNow'
import { deviceLink, learnedDeviceId } from '../lib/deviceLinks'
import { dayKey, fmt, fmtDayTime, fmtTime } from '../lib/format'
import { learnedHasForecast, learnedTitle } from '../lib/learned'
import { isDeviceModel } from '../lib/learned/types'
import { fmtPricePerKwh } from '../lib/money'
import { chargers, vehicles } from '../stores/inventory'

// The details of one device or car, one level below Learning: what was
// learned about it, the forecast its model gives, how closely it followed
// the plan, the plan's reason slot by slot and, for a battery, what its
// stored energy cost.  Only the sections that apply to the device are shown.
const route = useRoute()
const status = injectStatus()
const refresh = injectRefresh()

const id = computed(() => String(route.params.id ?? ''))
const car = computed(() => vehicles.value.find(v => v.vehicle_id === id.value) ?? null)
const device = computed(() => (status.value?.devices ?? []).find(d => d.device_id === id.value) ?? null)
const known = computed(() => car.value != null || device.value != null)
const label = computed(() => car.value?.label ?? device.value?.label ?? id.value)
const backTo = computed(() => deviceLink({ device_id: id.value, category: car.value ? 'vehicle' : device.value?.category }))

usePageTitle(
  () => (known.value ? label.value : status.value ? t('learning.details.unknown') : ''),
  () => [{ title: t('nav.items.learning'), to: '/learning' }],
  'learning',
)

// ── what was learned and the forecast model ──
const learned = ref<LearnedItem[]>([])
const learnedLoaded = ref(false)
async function loadLearned() {
  try {
    learned.value = (await fetchLearned({ deviceId: id.value })).filter(isDeviceModel).filter(i => learnedDeviceId(i) === id.value)
  } catch { learned.value = [] }
  learnedLoaded.value = true
}
watch(id, loadLearned, { immediate: true })
const forecasts = computed(() => learned.value.filter(learnedHasForecast))

// ── plan vs. measured ──
const RANGES = [
  { get label() { return t('learning.details.execution.range.day') }, days: 1 },
  { get label() { return t('learning.view.range.days', { n: 3 }) }, days: 3 },
  { get label() { return t('learning.view.range.days', { n: 7 }) }, days: 7 },
] as const
const range = ref<(typeof RANGES)[number]>(RANGES[0])
/** The ids the control loop books a device under: a car's charging is its charger's. */
const executionIds = computed(() => {
  if (!car.value) return [id.value]
  return [id.value, ...chargers.value.filter(c => c.default_vehicle === id.value || c.session?.vehicle_id === id.value).map(c => c.charger_id)]
})
const slots = ref<ExecutionSlot[]>([])
const executionLoaded = ref(false)
async function loadExecution() {
  try {
    const start = new Date(Date.now() - range.value.days * 86_400_000)
    slots.value = (await fetchExecution(start, executionIds.value)).slots ?? []
  } catch { slots.value = [] }
  executionLoaded.value = true
}
watch([id, range, () => executionIds.value.join(',')], loadExecution, { immediate: true })
const summary = computed(() => followSummary(slots.value))
const stats = computed(() => followStats(slots.value))
const rows = computed(() => [...slots.value].reverse())
const kw = (w: number | null | undefined) => (w == null ? '—' : fmt(w / 1000, 2))

// ── why, slot by slot ──
const { entryOf, now: planNow } = useControllable()
const planned = computed(() => entryOf(id.value) ?? null)
/** A time today as the clock shows it, on another day with its day. */
const when = (at: Date) => (dayKey(at) === dayKey(planNow.value) ? fmtTime(at) : fmtDayTime(at))
const spans = computed(() => reasonSpans(planned.value?.plan?.steps ?? [], planNow.value))
const showExecution = computed(() => planned.value != null || slots.value.length > 0)

// ── a battery: stored energy and its cost ──
const ledger = computed(() => (status.value?.ledger ?? []).find(l => l.device_id === id.value) ?? null)

const nothing = computed(() => learnedLoaded.value && executionLoaded.value
  && !learned.value.length && !showExecution.value && !ledger.value)
</script>

<template>
  <div v-if="known" :key="id" class="device-details">
    <p class="details-intro">
      <RouterLink class="section-link" :to="backTo" data-testid="details-back">{{ $t('learning.details.back', { name: label }) }}</RouterLink>
    </p>

    <!-- 1. What was learned: open, it is what the page is for. -->
    <section v-if="learned.length" class="full panel" data-testid="details-learned">
      <h2>{{ $t('learning.details.learned.title') }}</h2>
      <div v-for="item in learned" :key="item.id" class="details-model">
        <h3>{{ learnedTitle(item) }}</h3>
        <LearnedModel :item="item" part="learned" @refresh="loadLearned" />
      </div>
    </section>

    <!-- 2. The forecast model: long, folded. -->
    <details v-if="forecasts.length" class="full panel details-section" data-testid="details-forecast">
      <summary><h2>{{ $t('learning.details.forecast.title') }}</h2></summary>
      <div v-for="item in forecasts" :key="item.id" class="details-model">
        <LearnedModel :item="item" part="forecast" />
      </div>
    </details>

    <!-- 3. Plan vs. measured: the figures open, the slots folded. -->
    <section v-if="showExecution" class="full panel" data-testid="details-execution">
      <div class="details-head">
        <h2>{{ $t('learning.details.execution.title') }} <InfoHint>{{ $t('learning.details.execution.hint', { within: fmt(FOLLOW_W / 1000, 1) }) }}</InfoHint></h2>
        <RangeButtons :ranges="RANGES" :active="range" @pick="(r: typeof range) => (range = r)" />
      </div>
      <dl v-if="stats.compared" class="key-figures details-figures">
        <div>
          <dt>{{ $t('learning.details.execution.onPlan') }}</dt>
          <dd data-testid="execution-summary">{{ summary }}</dd>
        </div>
        <div v-if="stats.observed">
          <dt>{{ $t('learning.details.execution.watched') }}</dt>
          <dd>{{ fmt(stats.observed) }}</dd>
        </div>
      </dl>
      <p v-else class="details-answer" data-testid="execution-summary">{{ summary }}</p>
      <details v-if="rows.length" class="details-inner">
        <summary>{{ $t('learning.details.execution.slots', { n: fmt(rows.length) }, rows.length) }}</summary>
        <table class="details-table" data-testid="execution-table">
          <thead><tr>
            <th>{{ $t('learning.details.execution.col.time') }}</th>
            <th class="num">{{ $t('learning.details.execution.col.planned') }}</th>
            <th class="num">{{ $t('learning.details.execution.col.sent') }}</th>
            <th class="num">{{ $t('learning.details.execution.col.measured') }}</th>
            <th class="mark"><span class="sr-only">{{ $t('learning.details.execution.col.state') }}</span></th>
          </tr></thead>
          <tbody>
            <tr v-for="s in rows" :key="s.slot_start + s.device_id">
              <td class="when">{{ when(new Date(s.slot_start)) }}</td>
              <td class="num">{{ kw(s.planned_w) }}</td>
              <td class="num">{{ kw(s.setpoint_w) }}</td>
              <td class="num">{{ kw(s.measured_w) }}</td>
              <td class="mark">
                <Eye v-if="s.observed" :size="15" class="mark-watched" role="img" :aria-label="$t('learning.details.execution.observed')" />
                <TriangleAlert v-else-if="followed(s) === false" :size="15" class="mark-off" role="img" :aria-label="$t('learning.details.execution.off')" />
              </td>
            </tr>
          </tbody>
        </table>
      </details>
    </section>

    <!-- 4. Why, slot by slot: the coming slots, one row per reason, three shown. -->
    <section v-if="planned" class="full panel" data-testid="details-reasons">
      <h2>{{ $t('learning.details.reasons.title') }} <InfoHint>{{ $t('learning.details.reasons.hint') }}</InfoHint></h2>
      <p v-if="!spans.length" class="panel-hint">{{ $t('learning.details.reasons.none') }}</p>
      <ReasonFold v-else v-slot="{ items: shown }" :items="spans">
        <ol class="details-reasons">
          <li v-for="r in shown" :key="r.from.toISOString()" data-testid="reason-row">
            <span class="details-when">{{ when(r.from) }}–{{ fmtTime(r.to) }} <span class="pill pill-off">{{ modeName(r.mode) }}</span></span>
            <span class="details-why">
              <template v-if="r.reason">
                {{ reasonLead(backendText(r.reason)).text }}<InfoHint v-if="reasonLead(backendText(r.reason)).cut" :label="$t('learning.details.reasons.full')">{{ backendText(r.reason) }}</InfoHint>
              </template>
              <template v-else>—</template>
            </span>
          </li>
        </ol>
      </ReasonFold>
    </section>

    <!-- 5. A battery: stored energy and what it cost. -->
    <section v-if="ledger" class="full panel" data-testid="details-ledger">
      <h2>{{ $t('learning.details.ledger.title') }}</h2>
      <dl class="key-figures details-figures">
        <div>
          <dt>{{ $t('devices.page.stored') }}</dt>
          <dd>{{ fmt(ledger.stored_energy_kwh, 1) }} <span class="unit">/ {{ fmt(ledger.capacity_kwh, 1) }} kWh</span></dd>
        </div>
        <div>
          <dt>{{ $t('learning.details.ledger.paid') }} <InfoHint>{{ $t('learning.details.ledger.paidHint') }}</InfoHint></dt>
          <dd data-testid="ledger-paid">{{ fmtPricePerKwh(ledger.paid_per_kwh) }}</dd>
        </div>
        <div>
          <dt>{{ $t('learning.details.ledger.value') }} <InfoHint>{{ $t('learning.details.ledger.valueHint') }}</InfoHint></dt>
          <dd><LedgerBasis :entry="ledger" :label="label" @saved="refresh" /></dd>
        </div>
        <div v-if="ledger.wear_per_kwh != null" data-testid="device-wear">
          <dt>{{ $t('learning.details.ledger.wear') }} <InfoHint>{{ $t('learning.details.ledger.wearHint') }}</InfoHint></dt>
          <dd>{{ fmtPricePerKwh(ledger.wear_per_kwh) }}</dd>
        </div>
        <div v-if="ledger.trade_margin_per_kwh">
          <dt>{{ $t('learning.details.ledger.margin') }} <InfoHint>{{ $t('learning.details.ledger.marginHint') }}</InfoHint></dt>
          <dd>{{ fmtPricePerKwh(ledger.trade_margin_per_kwh) }}</dd>
        </div>
      </dl>
    </section>

    <p v-if="nothing" class="section-note" data-testid="details-nothing">{{ $t('learning.details.nothing') }}</p>
  </div>

  <div v-else-if="status" class="panel empty-state">
    <h2>{{ $t('devices.page.unknownTitle', { id }) }}</h2>
    <p>{{ $t('devices.page.unknownText') }}</p>
    <RouterLink class="btn btn-neutral" to="/learning">{{ $t('learning.view.backToLearning') }}</RouterLink>
  </div>
  <div v-else class="text-muted-foreground py-4 text-sm">{{ $t('devices.loading') }}</div>
</template>

<style scoped>
.details-intro { margin: 0 2px 12px; font-size: .86rem; }
.details-model + .details-model { margin-top: 18px; padding-top: 14px; border-top: 1px solid var(--border); }
.details-model h3 { margin: 0 0 6px; }
.details-section > summary { cursor: pointer; list-style: revert; }
.details-section > summary h2 { display: inline; margin: 0; }
.details-section[open] > summary { margin-bottom: 12px; }
.details-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; }
.details-head h2 { margin: 0; }
.details-head :deep(.range-btns) { margin-bottom: 0; }
.details-figures { margin-top: 12px; }
.details-figures .unit { font-size: .8rem; font-weight: 400; color: var(--muted-foreground); }
.details-answer { margin: 10px 0 6px; font-size: .95rem; }
.details-inner { margin-top: 12px; }
.details-inner > summary { cursor: pointer; font-size: .86rem; color: var(--muted-foreground); }
.details-table { margin-top: 8px; table-layout: fixed; width: 100%; font-size: .84rem; }
.details-table th, .details-table td { padding: 4px 4px; }
.details-table .when { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.details-table th:first-child { width: 34%; }
.details-table .mark { width: 24px; text-align: center; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
.mark-watched { color: var(--muted-foreground); vertical-align: -2px; }
.mark-off { color: #b45309; vertical-align: -2px; }
.details-reasons { list-style: none; margin: 8px 0 0; padding: 0; }
.details-reasons li { display: flex; flex-direction: column; gap: 3px; padding: 8px 0; border-top: 1px solid var(--border); min-width: 0; }
.details-reasons li:first-child { border-top: 0; }
.details-when { font-variant-numeric: tabular-nums; font-size: .86rem; font-weight: 600; }
.details-why { font-size: .86rem; overflow-wrap: anywhere; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
/* On a phone the model's figures wrap into two columns instead of the
   sideways strip of the other pages: nothing is cut off at the side. */
@media (max-width: 600px) {
  .details-model :deep(.kpis) { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); overflow-x: visible; }
  .details-model :deep(.kpis .card) { min-width: 0; overflow-wrap: anywhere; }
  /* The model's tables (a car's weekdays, …) fit the width in small type. */
  .details-model :deep(.table-scroll table) { width: 100%; min-width: 0; table-layout: fixed; font-size: .72rem; }
  .details-model :deep(.table-scroll th),
  .details-model :deep(.table-scroll td) { padding: 5px 2px; font-size: inherit; white-space: normal; overflow-wrap: anywhere; }
  /* The first column holds the row's name (a weekday): whole words. */
  .details-model :deep(.table-scroll th:first-child),
  .details-model :deep(.table-scroll td:first-child) { width: 20%; overflow-wrap: normal; }
  .details-model :deep(.table-scroll th) { overflow-wrap: normal; hyphens: auto; }
}
</style>
