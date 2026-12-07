<script setup>
import { ChevronDown, ChevronRight, Settings } from '@lucide/vue'
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import InfoHint from '../components/InfoHint.vue'
import PlotlyChart from '../components/PlotlyChart.js'
import RangeButtons from '../components/RangeButtons.vue'
import { savingsLink } from '../lib/deviceLinks'
import { gainClass } from '../lib/format'
import { useSavings } from '../composables/useSavings.js'

// The past in money: what the house cost with Nornwatt against a simulated
// house without it, on the same load, PV and prices.  Realized: what is
// booked.  Planned: what the active plan expects of today and the coming
// days, shown per day and in no total.  What each car, the batteries and each
// controlled device contributed is listed with a link to the page that shows it.
const {
  RANGES, range, pending, loaded, error, load, eur, buckets, totals, allTime, pct, days, planned, recomputed, bucketLabel,
  savingTraces, cumulativeTraces, costOverlayTraces, headline, panels, groups,
  savingTitle, savingLayout, cumulativeLayout, costLayout,
} = useSavings()
onMounted(() => load(range.value))

// What "without Nornwatt" means: each device on its own logic, as set per
// device (its baseline behaviour) — one line per device.
const baseline = computed(() => groups.value.flatMap(g => g.baseline ?? []))

// Today and the days the plan reaches, then the days before (newest first).
const today = computed(() => days.value.find(d => d.realized != null && d.planned != null) ?? null)
const coming = computed(() => days.value.filter(d => d.realized == null))
const past = computed(() => days.value.filter(d => d.planned == null).reverse())
const dayRows = computed(() => [
  ...[...coming.value].reverse().map(d => ({ d, kind: 'coming' })),
  ...(today.value ? [{ d: today.value, kind: 'today' }] : []),
  ...past.value.map(d => ({ d, kind: 'past' })),
])
// Realized savings to show.  The planned saving and the baseline are known
// from the first plan, before any slot is booked.
const hasData = computed(() => !!totals.value && buckets.value.length > 0)

// What the active plan still expects of each group over the days it reaches
// (the rest of today and the coming days): a forecast, in no total.
const plannedBy = computed(() => {
  const out = {}
  for (const d of planned.value?.days ?? [])
    for (const [id, v] of Object.entries(d.components ?? {})) out[id] = (out[id] ?? 0) + v
  return out
})
const plannedDays = computed(() => (planned.value?.days ?? []).reduce((a, d) => a + d.planned, 0))

// Day rows open to one row per group: realized, planned and expected as the
// day began, per car, the batteries and each device.
const open = ref(new Set())
const toggle = date => {
  const s = new Set(open.value)
  s.has(date) ? s.delete(date) : s.add(date)
  open.value = s
}
const labelOf = computed(() => Object.fromEntries(groups.value.map(g => [g.id, g.label])))
const order = computed(() => Object.fromEntries(groups.value.map((g, i) => [g.id, i])))
const componentsOf = d => Object.entries(d.components ?? {})
  .map(([id, c]) => ({ id, label: labelOf.value[id] ?? id, ...c }))
  .filter(c => [c.realized, c.planned, c.day_ahead].some(v => v != null && Math.abs(v) >= 0.005))
  .sort((a, b) => (order.value[a.id] ?? 99) - (order.value[b.id] ?? 99) || a.label.localeCompare(b.label))
const money = v => (v == null ? '—' : eur(v, true))
const dateTime = iso => new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
const dayLabel = iso => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })
</script>

<template>
  <div>
    <RangeButtons :ranges="RANGES" :active="pending ?? range" @pick="load" />

    <div v-if="error" class="bad" style="margin-bottom:8px;font-size:.82rem">⚠ {{ error }}</div>

    <div v-if="loaded && !buckets.length" class="panel savings-empty">
      <h2>No savings recorded in this window</h2>
      <p>
        Savings are booked per 15-minute slot by comparing the real house with the
        same house without Nornwatt, on the same load, PV and prices. The first
        numbers appear a few minutes after start. What the plan expects is below.
      </p>
    </div>

    <template v-if="hasData">
      <div class="kpis savings-kpis">
        <div class="card" data-testid="savings-headline">
          <div class="k">Saved</div>
          <div class="v" :class="gainClass(headline)">{{ eur(headline, true) }}</div>
          <div v-if="pct != null" class="savings-sub">{{ pct.toFixed(1) }} % of the cost without Nornwatt</div>
          <div class="savings-sub" data-testid="savings-realised">realized in this window</div>
        </div>
        <div class="card">
          <div class="k">Without Nornwatt</div>
          <div class="v">{{ eur(totals.uncontrolled_cost) }}</div>
          <div class="savings-sub">simulated · grid bill {{ eur(totals.uncontrolled_bill) }}</div>
        </div>
        <div class="card">
          <div class="k">With Nornwatt</div>
          <div class="v">{{ eur(totals.real_cost) }}</div>
          <div class="savings-sub">real · grid bill {{ eur(totals.real_bill) }}</div>
        </div>
        <div v-if="today" class="card" data-testid="savings-today">
          <div class="k">Today</div>
          <div class="v" :class="gainClass(today.realized + today.planned)">{{ eur(today.realized + today.planned, true) }}</div>
          <div class="savings-sub">{{ eur(today.realized, true) }} realized, {{ eur(today.planned, true) }} planned</div>
        </div>
        <div v-if="allTime" class="card">
          <div class="k">All time</div>
          <div class="v" :class="gainClass(allTime.real)">{{ eur(allTime.real, true) }}</div>
          <div class="savings-sub">over {{ (allTime.hours / 24).toFixed(1) }} days</div>
        </div>
      </div>

      <div class="panel full" data-testid="savings-overlay">
        <h2>Cost per {{ bucketLabel }}: without and with Nornwatt <InfoHint>Both houses on the same consumption, PV and prices. Where the solid line runs below the dashed one, Nornwatt saved; where it runs above, it spent more, usually to charge for later. The gap is what is realized; what the plan still expects is under "Realized and planned".</InfoHint></h2>
        <PlotlyChart :traces="costOverlayTraces" :layout="costLayout" height="280px" />
      </div>

      <div v-if="panels.length" class="panel full" data-testid="savings-breakdown">
        <h2>Where it comes from <InfoHint>Realized: booked in this window. Planned: what the current plan still expects of the rest of today and the coming days it reaches, a forecast that every new plan replaces and that is added to no total. Per day under "Realized and planned".</InfoHint></h2>
        <div class="link-list">
          <div class="link-row savings-cols">
            <span class="link-row-main" />
            <span class="link-row-value">Realized</span>
            <span class="link-row-value">Planned</span>
            <span class="link-row-chevron" />
          </div>
          <RouterLink v-for="p in panels" :key="p.id" :to="savingsLink(p)" class="link-row">
            <span class="link-row-main">{{ p.label }}<span
              v-if="p.wear != null" class="savings-sub block" data-testid="savings-breakdown-wear">of which wear {{ eur(p.wear, true) }}</span></span>
            <span class="link-row-value" :class="gainClass(p.saving)">{{ eur(p.saving, true) }}</span>
            <span class="link-row-value savings-planned" :class="gainClass(plannedBy[p.id] ?? 0)"
                  data-testid="savings-breakdown-planned">{{ planned ? eur(plannedBy[p.id] ?? 0, true) : '—' }}</span>
            <ChevronRight class="link-row-chevron" />
          </RouterLink>
          <div class="link-row savings-total">
            <span class="link-row-main">Saved</span>
            <span class="link-row-value" :class="gainClass(headline)">{{ eur(headline, true) }}</span>
            <span class="link-row-value savings-planned" :class="gainClass(plannedDays)">{{ planned ? eur(plannedDays, true) : '—' }}</span>
            <span class="link-row-chevron" />
          </div>
        </div>
      </div>

    </template>

      <div v-if="loaded && days.length" class="panel full" data-testid="savings-days">
        <h2>Realized and planned <InfoHint>Realized is booked from measurements. Planned is what the current plan expects of the hours still to come: a forecast that every new plan replaces, shown per day and added to no total. Energy charged today for tomorrow shows as a planned saving tomorrow.</InfoHint></h2>
        <table class="savings-days">
          <thead>
            <tr><th>Day</th><th>Realized</th><th>Planned</th><th>Expected as the day began</th></tr>
          </thead>
          <template v-for="r in dayRows" :key="r.d.date">
            <tbody>
              <tr :data-testid="`savings-day-${r.kind}`" class="savings-day" :class="{ open: open.has(r.d.date) }"
                  @click="toggle(r.d.date)">
                <td>
                  <component :is="open.has(r.d.date) ? ChevronDown : ChevronRight" :size="14" class="savings-day-chevron" />
                  {{ dayLabel(r.d.date) }}{{ r.kind === 'today' ? ' (today)' : '' }}
                </td>
                <td :class="r.d.realized == null ? '' : gainClass(r.d.realized)">{{ money(r.d.realized) }}</td>
                <td :class="r.d.planned == null ? '' : gainClass(r.d.planned)">{{ money(r.d.planned) }}</td>
                <td>{{ money(r.d.day_ahead) }}</td>
              </tr>
            </tbody>
            <tbody v-if="open.has(r.d.date)" class="savings-day-detail" data-testid="savings-day-components">
              <tr v-for="c in componentsOf(r.d)" :key="c.id">
                <td>{{ c.label }}</td>
                <td :class="c.realized == null ? '' : gainClass(c.realized)">{{ money(c.realized) }}</td>
                <td :class="c.planned == null ? '' : gainClass(c.planned)">{{ money(c.planned) }}</td>
                <td>{{ money(c.day_ahead) }}</td>
              </tr>
              <tr v-if="!componentsOf(r.d).length"><td colspan="4" class="panel-hint">Nothing per device for this day.</td></tr>
              <tr v-else-if="r.d.day_ahead != null && componentsOf(r.d).every(c => c.day_ahead == null)">
                <td colspan="4" class="panel-hint">Expected as the day began was kept only in total for this day.</td>
              </tr>
            </tbody>
          </template>
        </table>
        <p v-if="planned && Math.abs(planned.stored_at_end) >= 0.005" class="panel-hint" data-testid="savings-stored-at-end">
          When the plan ends, the batteries hold energy worth {{ eur(planned.stored_at_end, true) }} more than
          without Nornwatt (at the plan's own value of stored energy). It is in none of the days above.
        </p>
      </div>

    <template v-if="hasData">
      <div class="row2-eq">
        <div class="panel">
          <h2>Saving per {{ savingTitle }} <InfoHint>What each {{ bucketLabel === 'hour' ? 'step' : bucketLabel }} realized.</InfoHint></h2>
          <PlotlyChart :traces="savingTraces" :layout="savingLayout" height="260px" />
        </div>
        <div class="panel">
          <h2>Saving over time <InfoHint>Realized, added up over the window. Stored energy counts when it is used.</InfoHint></h2>
          <PlotlyChart :traces="cumulativeTraces" :layout="cumulativeLayout" height="260px" />
        </div>
      </div>

    </template>

      <div v-if="loaded && baseline.length" class="panel full" data-testid="savings-baseline">
        <h2>Compared with: your devices without Nornwatt <InfoHint>The same house, load, PV and prices, with every device on its own. What each one does there is a setting of the device: a row opens it. Battery wear counts in both houses and is part of what the batteries saved: each kWh stored costs the battery's purchase price ÷ (cycle life × capacity). Stored energy is costed when it is used, at what it cost to store it; charging saves nothing by itself, the saving is realized when the energy replaces grid power. Until then it shows as a planned saving of the day the plan uses it.</InfoHint></h2>
        <div class="link-list">
          <RouterLink v-for="b in baseline" :key="b.device_id" class="link-row"
                      :to="{ path: '/settings/devices', query: { device: b.device_id } }">
            <span class="link-row-main">
              {{ b.label }}
              <span class="link-row-sub" style="white-space:normal">· {{ b.text }}</span>
            </span>
            <span class="link-row-action"><Settings :size="14" /> Change in settings</span>
          </RouterLink>
        </div>
        <p v-if="recomputed" class="panel-hint" style="margin:10px 0 0" data-testid="savings-recomputed">
          Savings from {{ dateTime(recomputed.from) }} to {{ dateTime(recomputed.to) }} were recomputed against these
          settings from the 5-minute measurements. Earlier ones were compared with what the settings were then.
        </p>
      </div>
  </div>
</template>

<style scoped>
.savings-total { font-weight: 650; border-top: 2px solid var(--border); }
.savings-total .link-row-main { font-weight: 650; }
.link-row-chevron:empty { width: 16px; flex: none; }
.link-row .link-row-value { min-width: 5.5em; text-align: right; }
.savings-planned { font-weight: 500; }
.savings-cols { border-top: none; padding-top: 0; padding-bottom: 2px; }
.savings-cols .link-row-value { font-weight: 500; font-size: .78rem; color: var(--muted-foreground); }
.savings-days td:not(:first-child) { white-space: nowrap; }
.savings-day { cursor: pointer; }
.savings-day:hover td { background: var(--muted); }
.savings-day-chevron { display: inline; vertical-align: -2px; margin-right: 2px; color: var(--muted-foreground); }
.savings-day-detail td { border-top: none; padding-top: 2px; padding-bottom: 2px; font-size: .8rem; }
.savings-day-detail td:first-child { padding-left: 22px; color: var(--muted-foreground); }
</style>
