<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import { computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import AnswerLine from '../components/AnswerLine.vue'
import DetailsFold from '../components/DetailsFold.vue'
import InfoHint from '../components/InfoHint.vue'
import LevelsHelp from '../components/savings/LevelsHelp.vue'
import ProfileSummary from '../components/profiles/ProfileSummary.vue'
import EnergyFlowsPanel from '../components/savings/EnergyFlowsPanel.vue'
import SavingsLevels from '../components/savings/SavingsLevels.vue'
import SavingsTimeline from '../components/savings/SavingsTimeline.vue'
import TodayEnergy from '../components/savings/TodayEnergy.vue'
import { savingsLink } from '../lib/deviceLinks'
import type { Figure, Open } from '../lib/savings'
import { fmt, fmtDateTime, fmtKwh } from '../lib/format'
import { fmtMoney, roundsToZero } from '../lib/money'
import { figureWords, heldAmountWords, isMeasured, measuredWords, sinceWords, toneClass, waitWords, windowTitle } from '../lib/savings'
import { backendText } from '../i18n/backend'
import { rangeWords, savedHeader } from '../lib/savingsRange'
import { savingsRange } from '../stores/savingsRange'
import { useSavings } from '../composables/useSavings'
import type { Answer } from '../lib/answer'
import { t } from '../i18n'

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
  // Nothing measured for the group in the range: no amount, the state says so.
  saved: measuredWords(shownWindow.value?.by_group?.[g.id],
    shownWindow.value ? (shownWindow.value.group_states?.[g.id] ?? shownWindow.value.state) : 'not_measured',
    shownWindow.value?.since, true),
  held: shownWindow.value?.held_by_group?.[g.id] ?? null,
  // "Held for later" is the amount now, whatever the range: it waits for the
  // group's own state up to now (the 7-day figure), not the range's.
  heldWords: heldAmountWords(shownWindow.value?.held_by_group?.[g.id]?.open ?? 0,
    week.value ? (week.value.group_states?.[g.id] ?? week.value.state) : 'not_measured', week.value?.since),
  // The batteries' saving is net of their wear; this is that part of it
  // (+ = the real batteries were cycled less than those without Nornwatt).
  // It belongs to Saved: left out while that is not measured.
  wear: g.kind === 'batteries' && g.wear && totals.value && shownWindow.value
    && isMeasured(shownWindow.value.group_states?.[g.id] ?? shownWindow.value.state)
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

// In short: what was really saved over the last 7 days (never a forecast).
const answer = computed<Answer | null>(() => {
  if (!loaded.value) return null
  if (!week.value) return { tone: 'neutral', parts: [t('savings.answer.none')] }
  const w = measuredWords(week.value.saved, week.value.state, week.value.since)
  const head = week.value.state === 'not_measured' || week.value.state === 'measuring' ? w.text
    : w.tone === 'gain' ? t('savings.answer.saved', { amount: w.text })
    : w.tone === 'loss' ? t('savings.answer.lost', { amount: w.text }) : t('savings.answer.even')
  return { tone: w.tone === 'gain' ? 'ok' : 'neutral', parts: [head, windowTitle(7)] }
})
// The expert lines of the table per group: the batteries' wear, and the kWh
// and since when of what is held for later (both only once measured).
const groupDetails = computed(() => byGroup.value
  .map(g => ({ id: g.id, label: backendText(g.label), wear: g.wear, held: g.heldWords.hint ? '' : heldText(g.held, g.unit) }))
  .filter(g => g.wear != null || g.held))

// Within ten minor units (10 cents) of zero the amount is shown plainly in the neutral colour
// ("0.04 €"), not as words: a phrase does not fit the narrow table columns.
const words = figureWords
/** A key figure: its amount (as in the table), or that nothing is measured yet. */
const shown = (f: Figure) => (f.state === 'not_measured' || f.state === 'measuring'
  ? measuredWords(f.saved, f.state, f.since) : words(f.saved))
/** Nothing measured yet in any window: one line instead of three. */
const figuresWait = computed(() => waitWords(figures.value))
</script>

<template>
  <div>
    <div v-if="error" class="bad" style="margin-bottom:8px;font-size:.82rem">⚠ {{ error }}</div>

    <AnswerLine v-if="answer" :answer="answer" />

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
        <p v-if="figuresWait" class="figures-wait" data-testid="savings-wait">{{ figuresWait }}</p>
        <dl v-else-if="figures.length" class="key-figures">
          <div v-for="f in figures" :key="f.days" :data-testid="`savings-figure-${f.days}d`">
            <dt>{{ windowTitle(f.days) }}</dt>
            <dd :class="[toneClass(shown(f).tone), { 'figure-words': shown(f).tone == null }]">{{ shown(f).text }}</dd>
          </div>
        </dl>
        <p v-if="week && isMeasured(week.state)" class="panel-hint open-line" data-testid="savings-open">
          {{ $t('savings.page.openLine', { amount: fmtMoney(week.open, true) }) }}
        </p>
        <p v-else-if="loaded && !week" class="panel-hint" style="margin:0">
          {{ $t('savings.page.emptyShort') }} <InfoHint>{{ $t('savings.page.empty') }}</InfoHint>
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
          <span class="link-row-main">{{ backendText(g.label) }}</span>
          <span class="link-row-value" :class="toneClass(g.saved.tone)">{{ g.saved.text }}<InfoHint v-if="g.saved.hint" :label="g.saved.hint">{{ g.saved.hint }}</InfoHint></span>
          <span class="link-row-value">{{ g.heldWords.text }}<InfoHint v-if="g.heldWords.hint" :label="g.heldWords.hint">{{ g.heldWords.hint }}</InfoHint></span>
          <ChevronRight class="link-row-chevron" />
        </RouterLink>
      </div>
      <DetailsFold v-if="groupDetails.length" id="savings.breakdown">
        <ul class="row-list">
          <li v-for="g in groupDetails" :key="g.id" :data-testid="`savings-details-${g.id}`">
            <span class="savings-detail-name">{{ g.label }}</span>
            <span class="savings-sub">
              <span v-if="g.wear != null" class="block" data-testid="savings-breakdown-wear">{{ $t('savings.page.wear', { amount: fmtMoney(g.wear, true) }) }}</span>
              <span v-if="g.held" class="block" data-testid="savings-breakdown-held">{{ $t('savings.page.heldFor', { what: g.held }) }}</span>
            </span>
          </li>
        </ul>
      </DetailsFold>
    </div>
    </div>

    <!-- Below the saving: today's energy and where the energy went (not savings views: they keep their own window). -->
    <div class="energy-stack">
      <TodayEnergy />
      <EnergyFlowsPanel />
    </div>

      <ProfileSummary />
      <p v-if="recomputed" class="panel-hint" style="margin:-4px 0 14px" data-testid="savings-recomputed">
        {{ $t('savings.page.recomputed', { from: fmtDateTime(recomputed.from), to: fmtDateTime(recomputed.to) }) }}
      </p>
  </div>
</template>

<style scoped>
.savings-detail-name { flex: 0 0 9em; font-weight: 600; }
.link-row-chevron:empty { width: 16px; flex: none; }
.link-row .link-row-value { min-width: 5.5em; text-align: right; }
.figures-wait { margin: 0 0 6px; color: var(--muted-foreground); }
.figure-words { font-size: .95rem; font-weight: 500; color: var(--muted-foreground); }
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
.open-line { margin: 10px 0 0; }
.energy-stack { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr); margin-bottom: 14px; }
.energy-stack > * { min-width: 0; margin-bottom: 0; }
</style>
