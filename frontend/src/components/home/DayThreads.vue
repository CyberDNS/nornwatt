<script setup lang="ts">
import type { Component } from 'vue'
import type { Run } from '../../lib/dayThreads'
import type { TimelineData } from '../../lib/timeline/types'
import { Plug, TriangleAlert, Unplug } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchHouseTimeline } from '../../api'
import { usePolling } from '../../composables/usePolling'
import { injectStatus } from '../../composables/useStatus'
import { t } from '../../i18n'
import { foldLines, hourTicks, priceLine, pricePoints, windowFrom, xOf } from '../../lib/dayThreads'
import { fmtClock, fmtPower, fmtTime } from '../../lib/format'
import { fmtPrice, priceScale } from '../../lib/money'
import { planVersion } from '../../stores/status'

// The next 24 hours: the price on top and, under it, one line per device the
// plan controls (lib/dayThreads).  A line is flat while its device rests, a
// block above it while it takes energy, a paler one below while it gives
// energy; a car that is not plugged in has a dashed line and its expected
// charging as pale, outlined blocks.  A line opens its device.

export interface ThreadLine {
  id: string
  label: string
  to: string
  icon: Component
  /** The device's colour, as on every page. */
  color: string
  /** Its charge level or temperature ("60 %", "18.7 °C"). */
  level: string | null
  /** Its power while it draws or gives (W), else null. */
  powerW: number | null
  /** A plugged-in car: the charger it is plugged in at. */
  place: string | null
  /** A car: its goal, or when it is expected back. */
  note: string | null
  /** A car that will miss its goal: by how much. */
  warning: string | null
  /** A car that is not plugged in. */
  away: boolean
  active: boolean
  runs: Run[]
  /** The line in words for a screen reader. */
  aria: string
}

const props = defineProps<{ lines: ThreadLine[], now: Date }>()

const win = computed(() => windowFrom(props.now.getTime()))

// ── the price ──
const house = ref<TimelineData | null>(null)
// One request at a time: a call while one is out is run after it, so the
// answers come in the order asked and the newest one is what stays.
let loading = false
let again = false
async function loadPrice() {
  if (loading) { again = true; return }
  loading = true
  try { house.value = await fetchHouseTimeline('short') } catch { /* keep the last one */ } finally {
    loading = false
    if (again) { again = false; loadPrice() }
  }
}
usePolling(loadPrice, 5 * 60_000)
watch(planVersion, loadPrice)
const price = computed(() => {
  const rows = (house.value?.segments ?? []).filter(s => s.kind !== 'past').flatMap(s => s.rows)
  return priceLine(pricePoints(rows, win.value), win.value, house.value?.tariff?.variable ?? true)
})
// The price now is the live status's, the one the status bar shows, in the same
// form.  The plan's series only draws the bars and finds the cheapest time.
const status = injectStatus()
const nowPrice = computed(() => status.value?.current_price_per_kwh ?? null)
const nowText = computed(() => (nowPrice.value == null ? null : fmtPrice(nowPrice.value)))
// A price has arrived but the series has none yet (a new installation): fetch it again.
watch(nowPrice, (p) => { if (p != null && !loading && !price.value.bars.length && !price.value.fixed) loadPrice() })
const short = (v: number) => fmtPrice(v, priceScale().factor > 1 ? 0 : priceScale().short)
const edge = (left: number, room = 14) => (left < room ? 'start' : left > 100 - room ? 'end' : 'mid')
const priceAria = computed(() => {
  const p = price.value
  if (nowText.value == null) return t('home.next.price')
  return p.cheapest
    ? t('home.next.priceAria', { now: nowText.value, cheapest: short(p.cheapest.price), at: fmtTime(p.cheapest.at) })
    : t('home.next.priceFixedAria', { now: nowText.value })
})

// ── the hours ──
const ticks = computed(() => hourTicks(win.value).map(tk => ({ ...tk, text: fmtClock(tk.hour) })))

// ── the lines ──
const open = ref(false)
const fold = computed(() => foldLines(props.lines))
const shown = computed(() => (open.value ? props.lines : fold.value.shown))
/** The first expected block of a line carries the word. */
const firstExpected = (l: ThreadLine) => l.runs.find(r => r.expected)
</script>

<template>
  <div class="threads" data-testid="day-threads">
    <div class="line price-line" role="img" :aria-label="priceAria" data-testid="price-line">
      <span class="who price-now">
        <strong v-if="nowText" data-testid="price-now">{{ nowText }}</strong>
        <span class="sub">{{ nowText ? $t('home.next.perKwhNow') : $t('home.next.noPrice') }}</span>
      </span>
      <span v-if="price.bars.length" class="track price" aria-hidden="true">
        <span v-if="price.zero > 0" class="zero" :style="{ bottom: price.zero + '%' }" />
        <span
          v-for="b in price.bars" :key="b.left"
          :class="['price-bar', { cheap: b.cheap, negative: b.negative }]" data-testid="price-bar"
          :style="{ left: b.left + '%', width: `calc(${b.width}% + .5px)`, bottom: b.bottom + '%', height: b.height + '%' }"
        />
      </span>
    </div>
    <div v-if="price.cheapest" class="line notes" aria-hidden="true">
      <span />
      <span class="track note-track">
        <span :class="['note', edge(xOf(win, price.cheapest.at))]" :style="{ left: xOf(win, price.cheapest.at) + '%' }" data-testid="price-cheapest">
          {{ $t('home.next.cheapestAt', { price: short(price.cheapest.price), at: fmtTime(price.cheapest.at) }) }}
        </span>
      </span>
    </div>

    <RouterLink
      v-for="l in shown" :key="l.id" :to="l.to" :class="['line', 'thread', { active: l.active }]"
      :style="{ '--tone': l.color }" :aria-label="l.aria" data-testid="thread" :data-device="l.id"
    >
      <span class="who">
        <component :is="l.icon" :size="17" class="icon" aria-hidden="true" />
        <span class="name">{{ l.label }}</span>
        <span v-if="l.level || l.powerW != null || l.place" class="sub">
          <template v-if="l.level">{{ l.level }}</template>
          <b v-if="l.powerW != null">{{ fmtPower(Math.abs(l.powerW)) }}</b>
          <span v-if="l.place" class="place" data-testid="thread-place"><Plug :size="12" aria-hidden="true" />{{ l.place }}</span>
        </span>
        <span v-if="l.note" class="sub note-line">{{ l.note }}</span>
        <span v-if="l.warning" class="sub note-line warning" data-testid="thread-warning"><TriangleAlert :size="12" aria-hidden="true" class="warn-icon" />{{ l.warning }}</span>
      </span>
      <span :class="['track', { away: l.away }]" aria-hidden="true">
        <span class="string" />
        <Unplug v-if="l.away" :size="14" class="away-icon" data-testid="thread-unplugged" />
        <span
          v-for="r in l.runs" :key="r.at"
          :class="['run', r.up ? 'up' : 'down', { expected: r.expected }]" data-testid="thread-run"
          :data-at="new Date(r.at).toISOString()" :data-end="new Date(r.end).toISOString()"
          :style="{ left: r.left + '%', width: `calc(${r.width}% + .5px)`, height: r.height / 2 + '%' }"
        />
        <span
          v-if="firstExpected(l)" :class="['expected-word', edge(firstExpected(l)!.left)]"
          :style="{ left: firstExpected(l)!.left + '%' }" data-testid="thread-expected"
        >{{ $t('home.next.expected') }}</span>
      </span>
    </RouterLink>
    <button
      v-if="fold.folded.length" type="button" class="line fold" :aria-expanded="open" data-testid="threads-fold"
      @click="open = !open"
    >
      <span class="who fold-word">{{ open ? $t('home.next.foldLess') : $t('home.next.foldMore', { n: fold.folded.length }, fold.folded.length) }}</span>
      <span v-if="!open" class="track fold-names">{{ fold.folded.map(l => l.label).join(' · ') }}</span>
    </button>

    <div class="line hours" aria-hidden="true">
      <span class="legend"><i class="up" /> {{ $t('home.next.takes') }} <i class="down" /> {{ $t('home.next.gives') }}</span>
      <span class="track"><span v-for="tk in ticks" :key="tk.at" :class="['hour', edge(tk.left, 6)]" :style="{ left: tk.left + '%' }">{{ tk.text }}</span></span>
    </div>
  </div>
</template>

<style scoped>
.threads { --who: 124px; }
@media (min-width: 800px) { .threads { --who: 210px; } }
.line { display: grid; grid-template-columns: var(--who) minmax(0, 1fr); column-gap: 12px; align-items: center; }
.who { display: grid; grid-template-columns: 17px minmax(0, 1fr); column-gap: 8px; align-items: center; min-width: 0; }
/* A name is never cut off: it wraps. */
.name { font-weight: 600; overflow-wrap: anywhere; line-height: 1.25; }
.sub { grid-column: 2; color: var(--muted-foreground); font-size: .8rem; font-variant-numeric: tabular-nums; display: flex; flex-wrap: wrap; column-gap: 6px; }
.sub b { color: var(--tone); font-weight: 650; }
.note-line { font-size: .76rem; }
.place { display: inline-flex; align-items: center; gap: 3px; overflow-wrap: anywhere; min-width: 0; }
.warning { color: var(--destructive); display: block; }
.warn-icon { display: inline; vertical-align: -1px; margin-right: 3px; }
.icon { color: var(--muted-foreground); }
.active .icon { color: var(--tone); }
.price-now { grid-template-columns: 1fr; font-variant-numeric: tabular-nums; }
.price-now strong { font-size: 1.5rem; line-height: 1.1; font-weight: 650; letter-spacing: -.02em; }
.price-now .sub { grid-column: 1; }
.track { position: relative; display: block; height: 100%; min-height: 44px; }
.price { min-height: 62px; }
.zero { position: absolute; left: 0; right: 0; height: 1px; background: var(--muted-foreground); opacity: .6; }
.price-bar { position: absolute; background: color-mix(in srgb, var(--foreground) 16%, var(--background)); }
.price-bar.cheap { background: var(--success); }
.notes { margin-bottom: 8px; }
.note-track { min-height: 20px; }
.note { position: absolute; top: 2px; font-size: .76rem; font-weight: 600; color: var(--success); white-space: nowrap; transform: translateX(-50%); font-variant-numeric: tabular-nums; }
.note.start, .expected-word.start, .hour.start { transform: none; }
.note.end, .expected-word.end, .hour.end { transform: translateX(-100%); }
.thread { min-height: 52px; padding: 4px 0; border-radius: 8px; color: inherit; }
.thread:hover .name { text-decoration: underline; }
.thread:focus-visible, .fold:focus-visible { outline: 2px solid var(--ring); outline-offset: 2px; }
.string { position: absolute; left: 0; right: 0; top: 50%; height: 2px; margin-top: -1px; border-radius: 1px; background: color-mix(in srgb, var(--tone) 38%, transparent); }
/* Dashes drawn as a repeating gradient: a dashed border on a flat, rounded element is drawn solid by the browser. */
.away .string { left: 20px; border-radius: 0; background: repeating-linear-gradient(to right, color-mix(in srgb, var(--muted-foreground) 75%, transparent) 0 6px, transparent 6px 11px); }
.away-icon { position: absolute; left: 0; top: calc(50% - 7px); color: var(--muted-foreground); }
.run { position: absolute; background: var(--tone); }
.run.up { bottom: 50%; }
.run.down { top: 50%; background: color-mix(in srgb, var(--tone) 45%, var(--background)); }
/* Expected, not planned for sure: pale, outlined, with the word. */
.run.expected { background: color-mix(in srgb, var(--tone) 14%, var(--background)); border: 1.5px dashed var(--tone); border-bottom: 0; }
.expected-word { position: absolute; top: calc(50% + 5px); font-size: .7rem; font-weight: 600; color: var(--tone); line-height: 1; transform: translateX(-50%); white-space: nowrap; }
.fold { width: 100%; min-height: 44px; text-align: left; color: var(--muted-foreground); border-radius: 8px; }
.fold-word { grid-template-columns: 1fr; font-weight: 600; color: var(--primary); }
.fold-names { min-height: 0; font-size: .8rem; overflow-wrap: anywhere; }
.hours { margin-top: 2px; font-size: .74rem; color: var(--muted-foreground); }
.hours .track { min-height: 18px; }
.hour { position: absolute; transform: translateX(-50%); font-variant-numeric: tabular-nums; white-space: nowrap; }
.legend { display: flex; align-items: center; gap: 4px; white-space: nowrap; }
.legend i { width: 9px; height: 8px; background: var(--muted-foreground); border-bottom: 2px solid var(--muted-foreground); }
.legend i.down { background: color-mix(in srgb, var(--muted-foreground) 45%, transparent); border-bottom: 0; border-top: 2px solid var(--muted-foreground); margin-left: 8px; }
</style>
