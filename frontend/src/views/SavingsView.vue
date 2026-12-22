<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import { computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import InfoHint from '../components/InfoHint.vue'
import LevelsHelp from '../components/savings/LevelsHelp.vue'
import ProfileSummary from '../components/profiles/ProfileSummary.vue'
import SavingsLevels from '../components/savings/SavingsLevels.vue'
import SavingsTimeline from '../components/savings/SavingsTimeline.vue'
import { savingsLink } from '../lib/deviceLinks'
import type { Open } from '../lib/savings'
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
import { fmt, fmtDateTime, fmtKwh } from '../lib/format'
import { fmtMoney, roundsToZero } from '../lib/money'
import { figureWords, sinceWords, toneClass, windowName } from '../lib/savings'
=======
import { fmt, fmtDateTime, fmtEur, fmtKwh } from '../lib/format'
import { figureWords, sinceWords, toneClass, windowTitle } from '../lib/savings'
import { backendText } from '../i18n/backend'
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
import { rangeWords, savedHeader } from '../lib/savingsRange'
import { savingsRange } from '../stores/savingsRange'
import { useSavings } from '../composables/useSavings'

// What Nornwatt saved against a simulated house without it, on the same
// load, PV and prices.  Saved is what is settled: a saving counts once both
// houses have paid for the same energy.  What one house paid before the
// other is open, held for later, beside it and never in it.  All figures
// come from the server (lib/savings).  The timeline shows them over time;
// below, per group, with a link to the page of each group.
const { loaded, error, load, recomputed, groups, figures, totals, window: shownWindow } = useSavings()
onMounted(() => load())

// The summary keeps its fixed windows; its open money is the one open now.
const week = computed(() => figures.value.find(f => f.days === 7) ?? null)
const windowText = computed(() => rangeWords(savingsRange.value))

// Per group: saved over the range, and the money open now with its kWh.
const byGroup = computed(() => groups.value.map(g => ({
  ...g,
  saved: shownWindow.value?.by_group?.[g.id] ?? 0,
  held: shownWindow.value?.held_by_group?.[g.id] ?? null,
  // The batteries' saving is net of their wear; this is that part of it
  // (+ = the real batteries were cycled less than those without Nornwatt).
  wear: g.kind === 'batteries' && g.wear && totals.value
    ? (totals.value.uncontrolled_wear ?? 0) - (totals.value.real_wear ?? 0) : null,
})))
/** What the open money waits for: kWh, for heating & cooling also the
 *  device's own difference, and since when. */
function heldText(held: Open | null, unit: string | null | undefined): string {
  if (!held || (Math.abs(held.kwh ?? 0) < 0.005 && roundsToZero(held.open ?? 0))) return ''
  const parts = [fmtKwh(held.kwh)]
  if (held.delta != null && unit) parts.push(`${held.delta > 0 ? '+' : ''}${fmt(held.delta, 1)} ${unit}`)
  const since = sinceWords(held.since)
  if (since) parts.push(since)
  return parts.join(' · ')
}

// Within ten minor units (10 cents) of zero the amount is shown plainly in the neutral colour
// ("0.04 €"), not as words: a phrase does not fit the narrow table columns.
const words = figureWords
const money = (v: number | null | undefined) => (v == null ? '—' : words(v).text)
</script>

<template>
  <div>
    <div v-if="error" class="bad" style="margin-bottom:8px;font-size:.82rem">⚠ {{ error }}</div>

    <div class="savings-grid">
      <div class="panel area-timeline" data-testid="savings-timeline-panel">
        <h2>{{ $t('savings.page.timelineTitle') }} <InfoHint>
          <p>{{ $t('savings.page.timelineHelp.line') }}</p>
          <p>{{ $t('savings.page.timelineHelp.held') }}</p>
        </InfoHint></h2>
        <SavingsTimeline />
      </div>

      <div class="panel area-levels" data-testid="savings-levels-panel">
        <h2>{{ $t('savings.page.levelsTitle') }} <InfoHint><LevelsHelp /></InfoHint></h2>
        <SavingsLevels />
      </div>

      <section class="panel area-figures" :aria-label="$t('savings.page.saved')" data-testid="savings-summary">
        <h2>{{ $t('savings.page.saved') }}</h2>
        <dl v-if="figures.length" class="figures">
          <div v-for="f in figures" :key="f.days" :data-testid="`savings-figure-${f.days}d`">
            <dt>{{ windowTitle(f.days) }}</dt>
            <dd :class="toneClass(words(f.saved).tone)">{{ words(f.saved).text }}</dd>
          </div>
        </dl>
        <p v-if="week" class="panel-hint open-line" data-testid="savings-open">
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
          Held for later, not counted yet: {{ fmtMoney(week.open, true) }}
=======
          {{ $t('savings.page.openLine', { amount: fmtEur(week.open, true) }) }}
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
        </p>
        <p v-else-if="loaded" class="panel-hint" style="margin:0">
          {{ $t('savings.page.empty') }}
        </p>
      </section>

    <div v-if="byGroup.length" class="panel area-table" data-testid="savings-breakdown">
      <h2>{{ $t('savings.page.breakdownTitle') }} <InfoHint>
        <p>{{ $t('savings.page.breakdownHelp.range', { range: windowText }) }}</p>
        <p>{{ $t('savings.page.breakdownHelp.columns', { range: windowText }) }}</p>
      </InfoHint></h2>
      <div class="link-list">
        <div class="link-row savings-cols">
          <span class="link-row-main" />
          <span class="link-row-value" data-testid="savings-col-saved">{{ savedHeader(savingsRange) }}</span>
          <span class="link-row-value" data-testid="savings-col-held">{{ $t('savings.page.heldNow') }}</span>
          <span class="link-row-chevron" />
        </div>
        <RouterLink v-for="g in byGroup" :key="g.id" :to="savingsLink(g)" class="link-row" :data-testid="`savings-group-${g.id}`">
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
          <span class="link-row-main">{{ g.label }}<span v-if="g.wear != null" class="savings-sub block"
              data-testid="savings-breakdown-wear">of which wear {{ fmtMoney(g.wear, true) }}</span></span>
=======
          <span class="link-row-main">{{ backendText(g.label) }}<span v-if="g.wear != null" class="savings-sub block"
              data-testid="savings-breakdown-wear">{{ $t('savings.page.wear', { amount: fmtEur(g.wear, true) }) }}</span></span>
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
          <span class="link-row-value" :class="toneClass(words(g.saved).tone)">{{ words(g.saved).text }}</span>
          <span class="link-row-value">{{ money(g.held?.open ?? 0) }}<span v-if="heldText(g.held, g.unit)"
              class="savings-sub block held-sub" data-testid="savings-breakdown-held">{{ heldText(g.held, g.unit) }}</span></span>
          <ChevronRight class="link-row-chevron" />
        </RouterLink>
      </div>
    </div>
    </div>

      <ProfileSummary />
      <p v-if="recomputed" class="panel-hint" style="margin:-4px 0 14px" data-testid="savings-recomputed">
        {{ $t('savings.page.recomputed', { from: fmtDateTime(recomputed.from), to: fmtDateTime(recomputed.to) }) }}
      </p>
  </div>
</template>

<style scoped>
.link-row-chevron:empty { width: 16px; flex: none; }
.link-row .link-row-value { min-width: 5.5em; text-align: right; }
.savings-cols { border-top: none; padding-top: 0; padding-bottom: 2px; }
.savings-cols .link-row-value { font-weight: 500; font-size: .78rem; color: var(--muted-foreground); }
/* The same grid as the Plan page: the timeline across the top, the table
   (needs room for three columns) and the figures side by side below it. */
.savings-grid { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "timeline" "figures" "table" "levels"; margin-bottom: 14px; }
@media (min-width: 1000px) {
  .savings-grid { grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr);
    grid-template-areas: "timeline timeline" "table figures" "levels levels"; align-items: start; }
}
.savings-grid > * { min-width: 0; margin-bottom: 0; }
.area-timeline { grid-area: timeline; }
.area-table { grid-area: table; }
.area-figures { grid-area: figures; }
.area-levels { grid-area: levels; }
.figures { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 12px 18px; margin: 0; }
.figures dt { color: var(--muted-foreground); font-size: .76rem; }
.open-line { margin: 10px 0 0; }
/* What the open money waits for wraps under it, so the names keep their room. */
.held-sub { white-space: normal; max-width: 9.5em; margin-left: auto; line-height: 1.25; }
.figures dd { font-size: 1.2rem; font-weight: 650; font-variant-numeric: tabular-nums; margin: 0; }
</style>
