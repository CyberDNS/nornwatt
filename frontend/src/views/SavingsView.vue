<script setup>
import { ChevronDown, ChevronRight, Settings } from '@lucide/vue'
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import InfoHint from '../components/InfoHint.vue'
import SavingsTimeline from '../components/SavingsTimeline.vue'
import { savingsLink } from '../lib/deviceLinks'
import { fmtEur, fmtKwh } from '../lib/format'
import { causeLine, HELD_EXPLANATION, savedWords, sentence, toneClass, windowName } from '../lib/savings'
import { useSavings } from '../composables/useSavings.js'

// What Nornwatt saved against a simulated house without it, on the same
// load, PV and prices.  Saved is what was booked plus what the active plan
// expects from the energy the house holds now beyond the house without
// Nornwatt (lib/savings).  The timeline shows it over time; below, per
// group and per day, with a link to the page of each group.
const { RANGES, loaded, error, load, days, recomputed, groups, figures, planned, totals } = useSavings()
onMounted(() => load(RANGES[2]))   // the last 7 days: the figures, the groups and the days

const week = computed(() => figures.value.find(f => f.days === 7) ?? null)
const labelOf = computed(() => Object.fromEntries(groups.value.map(g => [g.id, g.label])))
const headline = computed(() => sentence(week.value))
const cause = computed(() => causeLine(week.value, labelOf.value))

// What "without Nornwatt" means: each device on its own logic, as set per
// device (its baseline behaviour) — one line per device.
const baseline = computed(() => groups.value.flatMap(g => g.baseline ?? []))

// Per group over the last 7 days: saved, what it holds now, what that is
// expected to bring.
const byGroup = computed(() => groups.value.map(g => ({
  ...g,
  saved: week.value?.by_group?.[g.id] ?? 0,
  held: week.value?.held_by_group?.[g.id] ?? null,
  // The batteries' saving is net of their wear; this is that part of it
  // (+ = the real batteries were cycled less than those without Nornwatt).
  wear: g.kind === 'batteries' && g.wear && totals.value
    ? (totals.value.uncontrolled_wear ?? 0) - (totals.value.real_wear ?? 0) : null,
})))
const unitOf = computed(() => Object.fromEntries(groups.value.map(g => [g.id, g.unit])))
/** Held for later in words: kWh, for heating & cooling also the device's own difference. */
function heldText(kwh, delta, unit) {
  if (kwh == null) return '—'
  const text = fmtKwh(kwh)
  return delta != null && unit ? `${text} · ${delta > 0 ? '+' : ''}${delta.toFixed(1)} ${unit}` : text
}

// Today and the days the plan reaches, then the days before (newest first).
const today = computed(() => days.value.find(d => d.realized != null && d.planned != null) ?? null)
const coming = computed(() => days.value.filter(d => d.realized == null))
const past = computed(() => days.value.filter(d => d.planned == null).reverse())
const dayRows = computed(() => [
  ...[...coming.value].reverse().map(d => ({ d, kind: 'coming' })),
  ...(today.value ? [{ d: today.value, kind: 'today' }] : []),
  ...past.value.map(d => ({ d, kind: 'past' })),
])

// Day rows open to one row per group.
const open = ref(new Set())
const toggle = date => {
  const s = new Set(open.value)
  s.has(date) ? s.delete(date) : s.add(date)
  open.value = s
}
const order = computed(() => Object.fromEntries(groups.value.map((g, i) => [g.id, i])))
const componentsOf = d => Object.entries(d.components ?? {})
  .map(([id, c]) => ({ id, label: labelOf.value[id] ?? id, unit: unitOf.value[id], ...c }))
  .filter(c => [c.saved, c.planned, c.held_kwh, c.expected].some(v => v != null && Math.abs(v) >= 0.005))
  .sort((a, b) => (order.value[a.id] ?? 99) - (order.value[b.id] ?? 99) || a.label.localeCompare(b.label))
/** A day's (or group's) expected value: of what it holds at the end, or
 *  for a day to come what the plan expects of it. */
const expectedOf = (r, x) => (r.kind === 'coming' ? x.planned : x.expected)
const words = v => savedWords(v)
const money = v => (v == null ? '—' : words(v).text)
const dateTime = iso => new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
const dayLabel = iso => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })
</script>

<template>
  <div>
    <div v-if="error" class="bad" style="margin-bottom:8px;font-size:.82rem">⚠ {{ error }}</div>

    <div class="panel full" data-testid="savings-summary">
      <p v-if="headline" class="savings-sentence" data-testid="savings-sentence">{{ headline }}</p>
      <p v-if="cause" class="savings-cause" data-testid="savings-cause">{{ cause }}</p>
      <div v-if="figures.length" class="kpis savings-kpis">
        <div v-for="f in figures" :key="f.days" class="card" :data-testid="`savings-figure-${f.days}d`">
          <div class="k">{{ windowName(f.days) === 'today' ? 'Today' : `Last ${windowName(f.days)}` }}</div>
          <div class="v" :class="toneClass(words(f.saved).tone)">{{ words(f.saved).text }}</div>
          <div class="savings-sub">{{ fmtKwh(Object.values(f.held_kwh).reduce((a, v) => a + v, 0)) }} held for later</div>
        </div>
      </div>
      <p v-else-if="loaded" class="panel-hint">
        Savings are booked per 15-minute slot by comparing the real house with the same house without
        Nornwatt, on the same load, PV and prices. The first numbers appear a few minutes after start.
      </p>
    </div>

    <div class="panel full" data-testid="savings-timeline-panel">
      <h2>Saved over time <InfoHint>{{ HELD_EXPLANATION }} The line is solid up to now and dotted where the active plan continues it; the bars are its change per day, or per hour over two days or less (outlined: the plan). A plan is a forecast that every new plan replaces.</InfoHint></h2>
      <SavingsTimeline />
    </div>

    <div v-if="byGroup.length" class="panel full" data-testid="savings-breakdown">
      <h2>Where it comes from <InfoHint>Over the last 7 days. Saved: booked, plus the change of what the energy held for later is expected to bring. Held for later: energy held now beyond the house without Nornwatt (for heating and cooling also the difference in the device's own unit). Expected: what the active plan expects it to bring.</InfoHint></h2>
      <div class="link-list">
        <div class="link-row savings-cols">
          <span class="link-row-main" />
          <span class="link-row-value">Saved</span>
          <span class="link-row-value">Held for later</span>
          <span class="link-row-value">Expected</span>
          <span class="link-row-chevron" />
        </div>
        <RouterLink v-for="g in byGroup" :key="g.id" :to="savingsLink(g)" class="link-row" :data-testid="`savings-group-${g.id}`">
          <span class="link-row-main">{{ g.label }}<span v-if="g.wear != null" class="savings-sub block"
              data-testid="savings-breakdown-wear">of which wear {{ fmtEur(g.wear, true) }}</span></span>
          <span class="link-row-value" :class="toneClass(words(g.saved).tone)">{{ words(g.saved).text }}</span>
          <span class="link-row-value">{{ heldText(g.held?.kwh ?? 0, g.held?.delta, g.unit) }}</span>
          <span class="link-row-value">{{ money(g.held?.expected ?? 0) }}</span>
          <ChevronRight class="link-row-chevron" />
        </RouterLink>
      </div>
    </div>

    <div v-if="loaded && days.length" class="panel full" data-testid="savings-days">
      <h2>Per day <InfoHint>Saved: what the day booked plus the change of what the energy held for later is expected to bring; the days add up to every window. Held for later and Expected: at the end of the day. For the days to come, Expected is what the active plan expects of them: a forecast that every new plan replaces.</InfoHint></h2>
      <table class="savings-days">
        <thead>
          <tr><th>Day</th><th>Saved</th><th>Held for later</th><th>Expected</th></tr>
        </thead>
        <template v-for="r in dayRows" :key="r.d.date">
          <tbody>
            <tr :data-testid="`savings-day-${r.kind}`" class="savings-day" :class="{ open: open.has(r.d.date) }"
                @click="toggle(r.d.date)">
              <td>
                <component :is="open.has(r.d.date) ? ChevronDown : ChevronRight" :size="14" class="savings-day-chevron" />
                {{ dayLabel(r.d.date) }}{{ r.kind === 'today' ? ' (today)' : r.kind === 'coming' ? ' (plan)' : '' }}
              </td>
              <td :class="r.d.saved == null ? '' : toneClass(words(r.d.saved).tone)">{{ money(r.d.saved) }}</td>
              <td>{{ heldText(r.d.held_kwh) }}</td>
              <td>{{ money(expectedOf(r, r.d)) }}</td>
            </tr>
          </tbody>
          <tbody v-if="open.has(r.d.date)" class="savings-day-detail" data-testid="savings-day-components">
            <tr v-for="c in componentsOf(r.d)" :key="c.id">
              <td>{{ c.label }}</td>
              <td :class="c.saved == null ? '' : toneClass(words(c.saved).tone)">{{ money(c.saved) }}</td>
              <td>{{ heldText(c.held_kwh, c.delta, c.unit) }}</td>
              <td>{{ money(expectedOf(r, c)) }}</td>
            </tr>
            <tr v-if="!componentsOf(r.d).length"><td colspan="4" class="panel-hint">Nothing per device for this day.</td></tr>
          </tbody>
        </template>
      </table>
      <p v-if="!planned" class="panel-hint" style="margin-top:8px">No plan yet: the days to come appear with the first plan.</p>
    </div>

      <div v-if="loaded && baseline.length" class="panel full" data-testid="savings-baseline">
        <h2>Compared with: your devices without Nornwatt <InfoHint>The same house, load, PV and prices, with every device on its own. What each one does there is a setting of the device: a row opens it. Battery wear counts in both houses and is part of what the batteries saved: each kWh stored costs the battery's purchase price ÷ (cycle life × capacity). Stored energy is costed when it is used, at what it cost to store it; charging saves nothing by itself, the saving is booked when the energy replaces grid power. Until then it is held for later and counts in Saved at what the active plan expects it to bring.</InfoHint></h2>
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
.link-row-chevron:empty { width: 16px; flex: none; }
.link-row .link-row-value { min-width: 5.5em; text-align: right; }
.savings-sentence { font-size: 1.05rem; font-weight: 600; margin: 0 0 4px; }
.savings-cause { font-size: .85rem; color: var(--muted-foreground); margin: 0 0 8px; }
.savings-cols { border-top: none; padding-top: 0; padding-bottom: 2px; }
.savings-cols .link-row-value { font-weight: 500; font-size: .78rem; color: var(--muted-foreground); }
.savings-days td:not(:first-child) { white-space: nowrap; }
.savings-day { cursor: pointer; }
.savings-day:hover td { background: var(--muted); }
.savings-day-chevron { display: inline; vertical-align: -2px; margin-right: 2px; color: var(--muted-foreground); }
.savings-day-detail td { border-top: none; padding-top: 2px; padding-bottom: 2px; font-size: .8rem; }
.savings-day-detail td:first-child { padding-left: 22px; color: var(--muted-foreground); }
</style>
