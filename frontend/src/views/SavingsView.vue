<script setup>
import { ChevronRight, Settings } from '@lucide/vue'
import { computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import InfoHint from '../components/InfoHint.vue'
import SavingsTimeline from '../components/SavingsTimeline.vue'
import { savingsLink } from '../lib/deviceLinks'
import { fmtEur, fmtKwh } from '../lib/format'
import { savedWords, toneClass, windowName } from '../lib/savings'
import { useSavings } from '../composables/useSavings.js'

// What Nornwatt saved against a simulated house without it, on the same
// load, PV and prices.  Saved is what was booked plus what the active plan
// expects from the energy the house holds now beyond the house without
// Nornwatt (lib/savings).  The timeline shows it over time; below, per
// group, with a link to the page of each group.
const { RANGES, loaded, error, load, recomputed, groups, figures, totals } = useSavings()
onMounted(() => load(RANGES[2]))   // the last 7 days: the figures and the groups

const week = computed(() => figures.value.find(f => f.days === 7) ?? null)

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
/** Held for later in words: kWh, for heating & cooling also the device's own difference. */
function heldText(kwh, delta, unit) {
  if (kwh == null) return '—'
  const text = fmtKwh(kwh)
  return delta != null && unit ? `${text} · ${delta > 0 ? '+' : ''}${delta.toFixed(1)} ${unit}` : text
}

// Within 10 cents of zero the amount is shown plainly in the neutral colour
// ("0.04 €"), not as words: a phrase does not fit the narrow table columns.
const words = v => {
  const w = savedWords(v)
  return w.tone === 'even' ? { text: fmtEur(v), tone: 'even' } : w
}
const money = v => (v == null ? '—' : words(v).text)
const dateTime = iso => new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
</script>

<template>
  <div>
    <div v-if="error" class="bad" style="margin-bottom:8px;font-size:.82rem">⚠ {{ error }}</div>

    <div class="savings-grid">
      <div class="panel area-timeline" data-testid="savings-timeline-panel">
        <h2>Saved over time <InfoHint>
          <p>The line is what Nornwatt saved: solid up to now, dotted where the active plan continues it.</p>
          <p>The bars below it are its change per day, or per hour over two days or less. Outlined bars are the plan: a forecast that every new plan replaces.</p>
        </InfoHint></h2>
        <SavingsTimeline />
      </div>

      <section class="panel area-figures" aria-label="Saved" data-testid="savings-summary">
        <h2>Saved</h2>
        <dl v-if="figures.length" class="figures">
          <div v-for="f in figures" :key="f.days" :data-testid="`savings-figure-${f.days}d`">
            <dt>{{ windowName(f.days) === 'today' ? 'Today' : `Last ${windowName(f.days)}` }}</dt>
            <dd :class="toneClass(words(f.saved).tone)">{{ words(f.saved).text }}</dd>
          </div>
        </dl>
        <p v-else-if="loaded" class="panel-hint" style="margin:0">
          Savings are booked per 15-minute slot by comparing the real house with the same house without
          Nornwatt, on the same load, PV and prices. The first numbers appear a few minutes after start.
        </p>
      </section>

    <div v-if="byGroup.length" class="panel area-table" data-testid="savings-breakdown">
      <h2>Where it comes from <InfoHint>
        <p>The last 7 days per group of devices.</p>
        <p>Held for later is energy a group holds now beyond the house without Nornwatt; Expected is what the active plan expects it to bring.</p>
      </InfoHint></h2>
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
    </div>

      <div v-if="loaded && baseline.length" class="panel full" data-testid="savings-baseline">
        <h2>Compared with: your devices without Nornwatt <InfoHint>
          <p>The same house, load, PV and prices, with every device on its own. What each one does there is a setting of the device: a row opens it.</p>
          <p>Battery wear counts in both houses. Stored energy is costed when it is used, so charging saves nothing by itself.</p>
        </InfoHint></h2>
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
.savings-cols { border-top: none; padding-top: 0; padding-bottom: 2px; }
.savings-cols .link-row-value { font-weight: 500; font-size: .78rem; color: var(--muted-foreground); }
/* The same grid as the Plan page: the timeline across the top, the table
   (needs room for four columns) and the figures side by side below it. */
.savings-grid { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "timeline" "figures" "table"; margin-bottom: 14px; }
@media (min-width: 1000px) {
  .savings-grid { grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr);
    grid-template-areas: "timeline timeline" "table figures"; align-items: start; }
}
.savings-grid > * { min-width: 0; margin-bottom: 0; }
.area-timeline { grid-area: timeline; }
.area-table { grid-area: table; }
.area-figures { grid-area: figures; }
.figures { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 12px 18px; margin: 0; }
.figures dt { color: var(--muted-foreground); font-size: .76rem; }
.figures dd { font-size: 1.2rem; font-weight: 650; font-variant-numeric: tabular-nums; margin: 0; }
</style>
