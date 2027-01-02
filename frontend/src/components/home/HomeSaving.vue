<script setup lang="ts">
import type { Figure } from '../../lib/savings'
import { computed, ref, watch } from 'vue'
import { fetchSavingsDays } from '../../api'
import { usePolling } from '../../composables/usePolling'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { fmt, fmtDate } from '../../lib/format'
import { fmtMoney } from '../../lib/money'
import { isMeasured, measuredWords, toneClass } from '../../lib/savings'
import { chosenProfile, useSavingsProfiles } from '../../stores/savingsProfile'

// Home's savings: what was saved in the last 30 days against the baseline
// chosen on the Savings page, its share of the electricity cost and how it
// added up.  The server gives all three (/api/savings?days=30: `window`);
// nothing is summed here.
const DAYS = 30
const figure = ref<Figure | null>(null)
const loaded = ref(false)
const { shown: profile } = useSavingsProfiles()

let asked = 0
async function load() {
  const n = ++asked
  try {
    const r = await fetchSavingsDays(DAYS, chosenProfile.value)
    if (n === asked) figure.value = r.window
  } catch { /* keep the last one */ } finally {
    if (n === asked) loaded.value = true
  }
}
usePolling(load, 5 * 60_000)
watch(chosenProfile, load)

const words = computed(() => measuredWords(figure.value?.saved, figure.value?.state ?? (loaded.value ? 'not_measured' : null), figure.value?.since))
const measured = computed(() => figure.value != null && figure.value.saved != null && isMeasured(figure.value.state))
const lost = computed(() => (figure.value?.saved ?? 0) < 0 && words.value.tone === 'loss')
/** The window starts later than 30 days back: since the profile's first day. */
const since = computed(() => {
  const f = figure.value
  return f?.since && Date.parse(f.since) > Date.parse(f.start) ? f.since : null
})
const what = computed(() => (since.value
  ? t(lost.value ? 'home.saving.sinceLost' : 'home.saving.since', { date: fmtDate(since.value) })
  : t(lost.value ? 'home.saving.lastLost' : 'home.saving.last', { n: DAYS })))
const sentence = computed(() => {
  const s = figure.value?.share
  // After "lost" the share and the figure carry no minus: the word says it.
  return s == null ? what.value : t('home.saving.share', { what: what.value, share: `${fmt((lost.value ? Math.abs(s) : s) * 100, 1)} %` })
})
// The word under the figure says which way it went, so neither a gain nor a loss carries a sign.
const amount = computed(() => (words.value.tone === 'gain' || lost.value ? fmtMoney(Math.abs(figure.value?.saved ?? 0)) : words.value.text))
const baseline = computed(() => (profile.value ? t('home.saving.comparedWith', { name: backendText(profile.value.name) }) : null))

// ── the curve: the saving added up day by day ──
const CW = 120
const CH = 54
const px = (v: number) => String(Math.round(v * 10) / 10)
const curve = computed(() => {
  const pts = figure.value?.curve ?? []
  if (pts.length < 2) return null
  const v = [0, ...pts.map(p => p.saved)]
  const lo = Math.min(0, ...v)
  const hi = Math.max(0, ...v)
  const span = hi - lo || 1
  const y = (s: number) => 3 + (CH - 6) * (1 - (s - lo) / span)
  const x = (i: number) => (i / (v.length - 1)) * CW
  const line = v.map((s, i) => `${i ? 'L' : 'M'}${px(x(i))} ${px(y(s))}`).join('')
  // The end dot is an HTML element over the chart (the SVG is stretched, a circle in it would not stay round).
  return { line, area: `${line}L${CW} ${px(y(0))}L0 ${px(y(0))}Z`, zero: y(0), endTop: `${(y(v[v.length - 1]) / CH) * 100}%` }
})
</script>

<template>
  <div class="saving" data-testid="home-saving">
    <div class="fig">
      <p
        :class="['amount', toneClass(words.tone), { words: !measured }]" data-testid="saving-amount"
        :aria-label="measured ? $t('home.saving.aria', { amount, what: sentence }) : undefined"
      >
        {{ amount }}
      </p>
      <div v-if="measured && curve" class="curvebox" :class="toneClass(words.tone)">
        <svg
          class="curve" :viewBox="`0 0 ${CW} ${CH}`"
          preserveAspectRatio="none" role="img" :aria-label="$t('home.saving.curveAria')" data-testid="saving-curve"
        >
          <line x1="0" :x2="CW" :y1="curve.zero" :y2="curve.zero" class="zero" />
          <path :d="curve.area" class="area" />
          <path :d="curve.line" class="line" />
        </svg>
        <span class="end" :style="{ top: curve.endTop }" aria-hidden="true" data-testid="saving-curve-end" />
      </div>
    </div>
    <p v-if="measured" class="what" data-testid="saving-sentence">{{ sentence }}</p>
    <p v-if="baseline" class="base" data-testid="saving-baseline">{{ baseline }}</p>
  </div>
</template>

<style scoped>
.saving { display: grid; gap: 4px; }
.fig { display: flex; align-items: center; gap: 18px; min-width: 0; }
.amount { margin: 0; white-space: nowrap; font-size: 2.5rem; line-height: 1.1; font-weight: 700; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
@media (min-width: 900px) { .amount { font-size: 3rem; } }
.amount.ok { color: var(--success); }
.amount.bad { color: var(--destructive); }
.amount.words { font-size: 1rem; font-weight: 500; color: var(--muted-foreground); letter-spacing: 0; }
.curvebox { position: relative; flex: 0 1 160px; min-width: 80px; height: 54px; color: var(--muted-foreground); }
.curvebox.ok { color: var(--success); }
.curvebox.bad { color: var(--destructive); }
.curve { display: block; width: 100%; height: 100%; overflow: visible; }
.end { position: absolute; right: 0; width: 9px; height: 9px; margin: -4.5px -4.5px 0 0; border-radius: 50%; background: currentColor; }
.curve .line { fill: none; stroke: currentColor; stroke-width: 2; vector-effect: non-scaling-stroke; stroke-linejoin: round; }
.curve .area { fill: currentColor; fill-opacity: .12; }
.curve .zero { stroke: var(--border); vector-effect: non-scaling-stroke; }
.what { margin: 0; font-size: .95rem; }
.base { margin: 0; font-size: .82rem; color: var(--muted-foreground); }
</style>
