<script setup lang="ts">
import type { PowerChargeLimits, Step } from '../../lib/dayPicture'
import type { RowKind } from '../../lib/dayPicture'
import type { TimelineData } from '../../lib/timeline/types'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchHouseTimeline } from '../../api'
import { usePolling } from '../../composables/usePolling'
import { t } from '../../i18n'
import { aboveLine, atWords, bandPath, blocks, cheapLimit, foldRows, gridLine, kwText, nextWords, niceTicks, pillLeft, priceTicks, runsOf, stepAt, stepLine, stepsOf, tickDecimals } from '../../lib/dayPicture'
import { hourTicks, windowFrom } from '../../lib/dayThreads'
import { fmt, fmtClock, fmtWhen } from '../../lib/format'
import { priceScale, priceValue } from '../../lib/money'
import { colours } from '../../stores/appearance'
import { planVersion } from '../../stores/status'

// The next 24 hours as one picture: the price, the house with what covers
// it, the batteries together and a line per car and heating or cooling
// device, all on one time axis; a column in front says what each is and does,
// the chart behind shows the plan.  Moving the mouse, dragging a finger or
// the arrow keys show a line with the time and, in each row, its value then;
// nothing else on the page changes.

export interface PictureLine {
  id: string
  label: string
  to: string
  kind: RowKind
  /** The device's colour, as on every page. */
  color: string
  /** Its charge level or temperature now ("60 %", "18.7 °C"). */
  level: string | null
  /** Its power now while it runs (W, + = takes), else null. */
  powerW: number | null
  /** What comes next when it is not the plan's next block ("charging now to 90 %"). */
  next: string | null
  /** What comes next when the plan has nothing for it (default: nothing planned). */
  idle?: string | null
  /** A car that will miss its goal. */
  warning: string | null
  /** A car that is not plugged in: its line is dashed, its charging expected. */
  away: boolean
  active: boolean
  /** Its planned power (kW, + = takes) … */
  steps: Step[]
  /** … and its level at the end of each step, in words. */
  levels: Step<string>[]
}

const props = defineProps<{
  lines: PictureLine[]
  /** The batteries together (null: the house has none). */
  batteries: { label: string, to: string, level: string | null, powerW: number | null } | null
  hasSolar: boolean
  /** The power charges of the grid connection (null: none). */
  powerCharge?: PowerChargeLimits | null
  now: Date
}>()

const QUARTER = 15 * 60_000
const win = computed(() => windowFrom(props.now.getTime()))
const when = (ms: number) => fmtWhen(new Date(ms), props.now)

// ── the house timeline: the price, the house's cover, the batteries ──
const house = ref<TimelineData | null>(null)
/** How long a request may take before it is given up and asked again (ms). */
const TIMEOUT_MS = 10_000
/** The first retry after a failed request, doubling up to a minute (ms). */
const RETRY_MS = 1_000
let aborter: AbortController | null = null
let again = false
let retry: ReturnType<typeof setTimeout> | undefined
let wait = RETRY_MS
let gone = false
// One request at a time; a call while one is out asks again once it is done.
// A request that takes too long is given up, and one that fails (or is given
// up) is asked again soon, not only on the next poll: the picture never
// waits minutes for a request that got lost.
async function load() {
  if (gone) return
  if (aborter) { again = true; return }
  clearTimeout(retry)
  const ctl = new AbortController()
  aborter = ctl
  const timer = setTimeout(() => ctl.abort(), TIMEOUT_MS)
  let failed = false
  try {
    house.value = await fetchHouseTimeline('short', ctl.signal)
    wait = RETRY_MS
  } catch {
    failed = true // keep the last one
  } finally {
    clearTimeout(timer)
    aborter = null
  }
  if (gone) return
  if (again) { again = false; load() } else if (failed) {
    retry = setTimeout(load, wait)
    wait = Math.min(wait * 2, 60_000)
  }
}
usePolling(load, 5 * 60_000)
watch(planVersion, load)
onUnmounted(() => { gone = true; clearTimeout(retry); aborter?.abort() })

/** The steps of a column of the rows ahead. */
function ahead<T>(pick: (r: Record<string, unknown>) => T | null | undefined): Step<T>[] {
  return (house.value?.segments ?? []).filter(s => s.kind !== 'past')
    .flatMap(s => stepsOf(s.rows as { t: string, hours?: number }[], win.value, r => pick(r as Record<string, unknown>),
      (s.step_minutes ?? 15) * 60_000))
}
const num = (v: unknown) => (typeof v === 'number' ? v : null)

// ── the width of the charts (all rows share the column) ──
const root = ref<HTMLElement | null>(null)
const axis = ref<HTMLElement | null>(null)
const W = ref(0)
const X0 = ref(0)
let observer: ResizeObserver | null = null
function measure() {
  if (!root.value || !axis.value) return
  W.value = axis.value.clientWidth
  X0.value = axis.value.getBoundingClientRect().left - root.value.getBoundingClientRect().left
}
onMounted(() => {
  observer = new ResizeObserver(measure)
  if (axis.value) observer.observe(axis.value)
  if (root.value) observer.observe(root.value)
  measure()
  addEventListener('pointerdown', outside)
  addEventListener('pointerup', up)
  addEventListener('pointercancel', up)
})
onUnmounted(() => {
  observer?.disconnect()
  removeEventListener('pointerdown', outside)
  removeEventListener('pointerup', up)
  removeEventListener('pointercancel', up)
})
const x = (ms: number) => (ms - win.value.from) / (win.value.until - win.value.from) * W.value

// ── the price ──
const price = computed(() => ahead(r => (num(r.price) == null ? null : priceValue(num(r.price) as number))))
const variable = computed(() => house.value?.tariff?.variable ?? true)
const PRICE_H = 104
const priceAxis = computed(() => {
  const v = price.value.map(s => s.v)
  if (!v.length) return null
  const lo = Math.min(...v)
  const hi = Math.max(...v)
  // Below zero the scale holds 0, so the zero line is drawn even when every price is negative.
  const ticks = priceTicks(lo, lo < 0 ? Math.max(hi, 0) : hi)
  const t0 = ticks[0]
  const t1 = ticks[ticks.length - 1]
  const y = (p: number) => 14 + (PRICE_H - 20) * (1 - (p - t0) / (t1 - t0))
  const limit = variable.value ? cheapLimit(price.value) : null
  const cheap = limit == null ? [] : runsOf(price.value, s => s.v <= limit + 1e-9)
  return { ticks, digits: tickDecimals(ticks), y, lo, hi, line: stepLine(price.value, x, y), cheap: cheap.map(r => stepLine(r, x, y)), limit }
})
const unit = computed(() => priceScale().unit)
const priceText = (v: number) => `${fmt(v, priceScale().short)} ${unit.value}`
const priceAria = computed(() => {
  const a = priceAxis.value
  if (!a) return t('home.picture.noPrice')
  if (a.hi - a.lo < 1e-9 || a.limit == null) return t('home.picture.priceFlatAria', { price: priceText(a.lo) })
  const first = price.value.find(s => s.v <= (a.limit as number) + 1e-9)
  return t('home.picture.priceAria', { lo: priceText(a.lo), hi: priceText(a.hi), at: first ? when(first.at) : '' })
})

// ── the house and what covers it (the server splits it) ──
// With a power charge the house is everything that goes through the meter
// (the cars and the charging batteries too), the grid at the bottom where
// its line is; without one, the house without the cars, solar at the bottom.
const line = computed(() => gridLine(props.powerCharge))
const meter = computed(() => !!line.value && !!house.value?.meter)
const cover = computed(() => ahead((r) => {
  const [s, b, g, left] = meter.value
    ? [num(r.meter_solar_kw), num(r.meter_battery_kw), num(r.meter_grid_kw), num(r.meter_left_kw)]
    : [num(r.cover_solar_kw), num(r.cover_battery_kw), num(r.cover_grid_kw), num(r.solar_left_kw)]
  if (s == null && b == null && g == null) return null
  return { solar: s ?? 0, battery: b ?? 0, grid: g ?? 0, left: left ?? 0, pv: num(r.solar_kw) ?? 0 }
}))
const shares = computed(() => (meter.value ? house.value?.meter : house.value?.cover) ?? null)
/** What the grid has above the line per step (kW). */
const above = computed(() => (meter.value && line.value
  ? aboveLine(cover.value.map(s => ({ at: s.at, end: s.end, v: s.v.grid })), line.value.kw)
  : []))
const lineText = computed(() => (line.value
  ? t(line.value.kind === 'peak' ? 'home.picture.gridPeak' : 'home.picture.gridLimit', { power: lineKw(line.value.kw) })
  : ''))
/** The line's power as a tariff names it: "3 kW", "4.1 kW". */
function lineKw(kw: number) {
  const whole = Math.abs(kw - Math.round(kw)) < 0.05
  return `${fmt(kw, whole ? 0 : 1)} kW`
}
const pct = (v: number | null | undefined) => `${fmt((v ?? 0) * 100, 0)} %`
const leftOver = computed(() => (shares.value?.solar_left_kwh ?? 0) > 0.05)
const keys = computed(() => {
  const c = colours()
  const out: { key: string, name: string, color: string, share: number | null }[] = []
  if (props.hasSolar) out.push({ key: 'solar', name: t('home.picture.solar'), color: c.group('solar'), share: shares.value?.solar ?? null })
  if (props.batteries) out.push({ key: 'battery', name: props.batteries.label, color: c.group('battery'), share: shares.value?.battery ?? null })
  out.push({ key: 'grid', name: t('home.picture.grid'), color: 'var(--series-cover-grid)', share: shares.value?.grid ?? null })
  return out
})
const HOUSE_H = 128
const houseAxis = computed(() => {
  if (!cover.value.length) return null
  const m = meter.value
  const lineKw = m && line.value ? line.value.kw : 0
  const top = Math.max(0.5, lineKw * 1.1, ...cover.value.map(s => s.v.solar + s.v.battery + s.v.grid + (m ? s.v.left : 0)),
    ...cover.value.map(s => s.v.pv))
  const ticks = niceTicks(0, top, 4)
  const hi = ticks[ticks.length - 1]
  const y = (v: number) => 14 + (HOUSE_H - 16) * (1 - v / hi)
  const band = (pick: (v: { solar: number, battery: number, grid: number, left: number }) => [number, number]) =>
    bandPath(cover.value.map(s => ({ at: s.at, end: s.end, v: pick(s.v) })), x, y)
  if (m) {
    // The grid at the bottom, then the batteries, then solar and what it has left over.
    return {
      ticks, y,
      pv: leftOver.value ? band(v => [v.grid + v.battery, v.grid + v.battery + v.solar + v.left]) : '',
      grid: band(v => [0, v.grid]),
      battery: band(v => [v.grid, v.grid + v.battery]),
      solar: band(v => [v.grid + v.battery, v.grid + v.battery + v.solar]),
      above: bandPath(above.value.map(s => ({ at: s.at, end: s.end, v: [lineKw, lineKw + s.v] as [number, number] })), x, y),
      lineY: y(lineKw),
    }
  }
  return {
    ticks, y,
    pv: leftOver.value ? bandPath(cover.value.map(s => ({ at: s.at, end: s.end, v: [0, s.v.pv] as [number, number] })), x, y) : '',
    solar: band(v => [0, v.solar]),
    battery: band(v => [v.solar, v.solar + v.battery]),
    grid: band(v => [v.solar + v.battery, v.solar + v.battery + v.grid]),
    above: '',
    lineY: null,
  }
})
const houseAria = computed(() => {
  const parts = keys.value.map(k => t('home.picture.share', { name: k.name, pct: pct(k.share) }))
  if (!meter.value) return t('home.picture.houseAria', { parts: parts.join(', ') })
  parts.push(lineText.value)
  if (above.value.length) {
    parts.push(t(line.value?.kind === 'peak' ? 'home.picture.newPeakAria' : 'home.picture.aboveLimitAria',
      { at: when(above.value[0].at) }))
  }
  return t('home.picture.meterAria', { parts: parts.join(', ') })
})

// ── the device rows ──
interface Row extends PictureLine { batteries?: boolean }
const batteryRow = computed<Row | null>(() => {
  const b = props.batteries
  if (!b) return null
  const steps = ahead(r => num(r.battery_kw))
  const levels = ahead(r => (num(r.soc_pct) == null ? null : `${fmt(num(r.soc_pct) as number, 0)} %`))
  return {
    id: 'batteries', label: b.label, to: b.to, kind: 'battery', color: colours().group('battery'), level: b.level,
    powerW: b.powerW, next: null, warning: null, away: false, active: b.powerW != null && Math.abs(b.powerW) > 50, steps, levels, batteries: true,
  }
})
const rows = computed<Row[]>(() => [...(batteryRow.value ? [batteryRow.value] : []), ...props.lines])
const open = ref(false)
const fold = computed(() => foldRows(rows.value))
const shown = computed(() => (open.value ? rows.value : fold.value.shown))

const powerNow = (r: Row) => (r.powerW != null && Math.abs(r.powerW) > 50 ? kwText(r.powerW / 1000) : null)

interface Drawn {
  row: Row
  next: string
  aria: string
  H: number
  zero: number
  blocks: ReturnType<typeof blocks>
  labels: { x: number, y: number, text: string }[]
}
const drawn = computed<Drawn[]>(() => shown.value.map((row) => {
  const steps = row.steps
  const pos = steps.some(s => s.v >= 0.03) || !steps.some(s => s.v <= -0.03)
  const neg = steps.some(s => s.v <= -0.03)
  const up = pos ? 26 : 0
  const dn = neg ? 20 : 0
  const tp = pos ? 15 : 5
  const H = tp + up + dn + (neg ? 15 : 3)
  const zero = tp + up
  const bl = blocks(steps, x, zero, up, dn)
  const labels: Drawn['labels'] = []
  if (row.kind !== 'cooling' && row.kind !== 'heating') {
    let last = -99
    for (const b of bl) {
      const cx = Math.min(Math.max(x((b.at + b.end) / 2), 22), W.value - 22)
      if (cx - last <= 58) continue
      labels.push({ x: cx, y: b.up ? tp - 4 : zero + dn + 12, text: kwText(b.peak) })
      last = cx
    }
  }
  // The batteries' plan comes with the house timeline: nothing to say until it is there.
  const next = row.batteries && !house.value ? ''
    : row.next ?? nextWords(row.kind, steps, win.value, when, row.away) ?? row.idle ?? t('home.picture.next.nothingPlanned')
  const aria = [row.label, powerNow(row), row.level, next, row.warning].filter(Boolean).join(', ')
  return { row, next, aria, H, zero, blocks: bl, labels }
}))

// ── the hours ──
const ticks = computed(() => {
  const every = W.value && W.value < 480 ? 6 : 3
  let tomorrow = false
  return hourTicks(win.value, every).map((tk) => {
    const first = tk.hour === 0 && !tomorrow
    if (tk.hour === 0) tomorrow = true
    return { ...tk, x: Math.min(Math.max(x(tk.at), 16), W.value - 16), text: fmtClock(tk.hour), day: first ? t('home.picture.tomorrow') : null }
  })
})

// ── reading values: a moment, its line and each row's value then ──
const g0 = computed(() => Math.floor(win.value.from / QUARTER) * QUARTER)
const slots = computed(() => Math.ceil((win.value.until - g0.value) / QUARTER))
const idx = ref(-1)
watch(win, () => { if (idx.value >= slots.value) idx.value = slots.value - 1 })
const moment = computed(() => {
  if (idx.value < 0) return null
  const a = Math.max(g0.value + idx.value * QUARTER, win.value.from)
  const e = Math.min(g0.value + (idx.value + 1) * QUARTER, win.value.until)
  return { at: a, probe: a + 1, cx: x((a + e) / 2), label: fmtWhen(new Date(g0.value + idx.value * QUARTER), props.now) }
})
const scrub = computed(() => moment.value != null)
let down = false
function fromX(clientX: number) {
  if (!root.value || !W.value) return
  const xx = clientX - root.value.getBoundingClientRect().left - X0.value
  if (xx < -8) { idx.value = -1; return }
  const at = win.value.from + Math.min(Math.max(xx / W.value, 0), 0.99999) * (win.value.until - win.value.from)
  idx.value = Math.min(slots.value - 1, Math.max(0, Math.floor((at - g0.value) / QUARTER)))
}
function onDown(e: PointerEvent) {
  if ((e.target as HTMLElement | null)?.closest('a, button')) return
  down = true
  fromX(e.clientX)
}
function onMove(e: PointerEvent) { if (down || e.pointerType === 'mouse') fromX(e.clientX) }
function onLeave(e: PointerEvent) { if (e.pointerType === 'mouse') idx.value = -1 }
function up() { down = false }
function outside(e: PointerEvent) { if (root.value && !root.value.contains(e.target as Node)) idx.value = -1 }
const range = ref<HTMLInputElement | null>(null)
function onRange(e: Event) { idx.value = Number((e.target as HTMLInputElement).value) }
const rangeText = computed(() => moment.value?.label ?? t('home.picture.momentNone'))
watch(idx, async () => { await nextTick(); if (range.value) range.value.value = String(idx.value) })

/** A value pill beside the line: right of it while it fits, else left (its
 *  width guessed from its longest line, as it is not drawn yet). */
function pillStyle(text: string | null) {
  if (!moment.value || !text) return {}
  const width = Math.max(...text.split('\n').map(l => l.length)) * 7.6 + 20
  return { left: `${pillLeft(moment.value.cx, width, W.value)}px` }
}
const timeStyle = computed(() => (moment.value
  ? { left: `${X0.value + Math.min(Math.max(moment.value.cx, 48), W.value - 48)}px` }
  : {}))
const cursorStyle = computed(() => (moment.value ? { left: `${X0.value + moment.value.cx}px` } : {}))

const pricePill = computed(() => {
  const s = moment.value && stepAt(price.value, moment.value.probe)
  return s ? priceText(s.v) : null
})
const housePill = computed(() => {
  const s = moment.value && stepAt(cover.value, moment.value.probe)
  if (!s) return null
  const v = s.v
  const parts = [t('home.picture.at.uses', { power: kwText(v.solar + v.battery + v.grid) })]
  if (v.solar > 0.015) parts.push(t('home.picture.at.solar', { power: kwText(v.solar) }))
  if (v.battery > 0.015) parts.push(t('home.picture.at.batteries', { power: kwText(v.battery) }))
  if (v.grid > 0.015) parts.push(t('home.picture.at.grid', { power: kwText(v.grid) }))
  if (v.left > 0.05) parts.push(t('home.picture.at.leftOver', { power: kwText(v.left) }))
  const over = above.value.length && moment.value ? stepAt(above.value, moment.value.probe) : null
  if (over) parts.push(t(line.value?.kind === 'peak' ? 'home.picture.at.abovePeak' : 'home.picture.at.aboveLimit', { power: kwText(over.v) }))
  return parts.join('\n')
})
function rowPill(r: Row): string | null {
  const m = moment.value
  if (!m || r.kind === 'guest') return null
  const kw = stepAt(r.steps, m.probe)?.v ?? 0
  const level = stepAt(r.levels, m.probe)?.v ?? null
  return atWords(r.kind, kw, level, { away: r.away, expected: r.away })
}
</script>

<template>
  <div
    ref="root" :class="['picture', { scrub }]" data-testid="day-picture"
    @pointerdown="onDown" @pointermove="onMove" @pointerleave="onLeave"
  >
    <p v-if="!house" class="row waiting" data-testid="picture-loading">{{ $t('home.picture.loading') }}</p>

    <!-- the price, while it changes (a fixed price is in the bar) -->
    <div v-if="house && variable" class="row big" role="img" :aria-label="priceAria" data-testid="picture-row" data-row="price">
      <div class="who">
        <span class="n">{{ $t('home.picture.price') }}</span>
        <span class="nx" data-testid="price-sub">{{ priceAxis ? $t('home.picture.perKwh', { unit }) : $t('home.picture.noPrice') }}</span>
        <span v-if="priceAxis?.cheap.length" class="key"><i class="cheap" />{{ $t('home.picture.cheapest') }}</span>
      </div>
      <div class="chart" aria-hidden="true">
        <svg v-if="priceAxis && W" :height="PRICE_H" :viewBox="`0 0 ${W} ${PRICE_H}`" data-testid="price-chart">
          <line
            v-for="v in priceAxis.ticks" :key="v" x1="0" :x2="W" :y1="priceAxis.y(v)" :y2="priceAxis.y(v)"
            :class="['grid', { zero: v === 0 && priceAxis.lo < 0 }]"
          />
          <path :d="priceAxis.line" class="price-line" />
          <path v-for="(d, i) in priceAxis.cheap" :key="i" :d="d" class="price-cheap" data-testid="price-cheap" />
          <text
            v-for="(v, i) in priceAxis.ticks" :key="`t${v}`" :x="W" :y="priceAxis.y(v) - 3" text-anchor="end"
          >{{ fmt(v, priceAxis.digits) }}{{ i === priceAxis.ticks.length - 1 ? ` ${unit}` : '' }}</text>
        </svg>
        <span v-if="pricePill" class="pill" :style="pillStyle(pricePill)" data-testid="pill">{{ pricePill }}</span>
      </div>
    </div>

    <!-- the house and what covers it -->
    <div v-if="houseAxis" class="row big" role="img" :aria-label="houseAria" data-testid="picture-row" data-row="house">
      <div class="who">
        <span class="n">{{ $t('home.picture.house') }}</span>
        <span class="nx" data-testid="house-sub">{{ meter ? $t('home.picture.meterSub') : $t('home.picture.houseSub') }}</span>
        <span v-for="k in keys" :key="k.key" class="key" :data-testid="`house-key-${k.key}`">
          <i :style="{ background: k.color }" />{{ $t('home.picture.share', { name: k.name, pct: pct(k.share) }) }}
        </span>
        <span v-if="leftOver" class="key" data-testid="house-key-left"><i class="left" />{{ $t('home.picture.leftOver') }}</span>
        <span v-if="meter" class="key" data-testid="house-key-line"><i class="line" />{{ lineText }}</span>
        <span v-if="above.length" class="key" data-testid="house-key-above">
          <i class="above" />{{ line?.kind === 'peak' ? $t('home.picture.newPeak') : $t('home.picture.aboveLimit') }}
        </span>
      </div>
      <div class="chart" aria-hidden="true">
        <svg v-if="W" :height="HOUSE_H" :viewBox="`0 0 ${W} ${HOUSE_H}`" data-testid="house-chart">
          <line v-for="v in houseAxis.ticks" :key="v" x1="0" :x2="W" :y1="houseAxis.y(v)" :y2="houseAxis.y(v)" class="grid" />
          <path v-if="houseAxis.pv" :d="houseAxis.pv" class="left-area" data-testid="house-left" />
          <path :d="houseAxis.solar" :fill="colours().group('solar')" data-testid="house-solar" />
          <path :d="houseAxis.battery" :fill="colours().group('battery')" data-testid="house-battery" />
          <path :d="houseAxis.grid" class="grid-area" data-testid="house-grid" />
          <path v-if="houseAxis.above" :d="houseAxis.above" class="above-area" data-testid="house-above" />
          <line
            v-if="houseAxis.lineY != null" x1="0" :x2="W" :y1="houseAxis.lineY" :y2="houseAxis.lineY"
            class="limit-line" data-testid="house-line"
          />
          <text
            v-for="(v, i) in houseAxis.ticks" :key="`t${v}`" :x="W" :y="houseAxis.y(v) - 3" text-anchor="end"
          >{{ fmt(v, 0) }}{{ i === houseAxis.ticks.length - 1 ? ' kW' : '' }}</text>
        </svg>
        <span v-if="housePill" class="pill high" :style="pillStyle(housePill)" data-testid="pill">{{ housePill }}</span>
      </div>
    </div>
    <p v-else-if="house" class="row waiting">{{ $t('home.picture.waiting') }}</p>

    <!-- the batteries together, then a line per car and heating or cooling device -->
    <div
      v-for="d in drawn" :key="d.row.id" class="row" :style="{ '--tone': d.row.color }"
      data-testid="picture-row" :data-row="d.row.id"
    >
      <div class="who">
        <RouterLink :to="d.row.to" class="n" :aria-label="d.aria" data-testid="row-name"><i />{{ d.row.label }}</RouterLink>
        <span v-if="powerNow(d.row) || d.row.level" class="st">
          <em v-if="powerNow(d.row)" data-testid="row-power">{{ powerNow(d.row) }}</em>
          {{ d.row.level ?? '' }}
        </span>
        <span class="nx" data-testid="row-next">{{ d.next }}</span>
        <span v-if="d.row.warning" class="nx warn" data-testid="row-warning">{{ d.row.warning }}</span>
      </div>
      <div class="chart" aria-hidden="true">
        <svg v-if="W" :height="d.H" :viewBox="`0 0 ${W} ${d.H}`">
          <line
            x1="0" :x2="W" :y1="d.zero" :y2="d.zero" :class="['base', { away: d.row.away }]"
            :data-testid="d.row.away ? 'row-away' : undefined"
          />
          <path
            v-for="b in d.blocks" :key="b.at" :d="b.d"
            :class="['block', { give: !b.up, expected: d.row.away }]" data-testid="row-block"
            :data-at="new Date(b.at).toISOString()" :data-end="new Date(b.end).toISOString()" :data-up="b.up"
          />
          <text v-for="l in d.labels" :key="l.x" :x="l.x" :y="l.y" text-anchor="middle" class="lab">{{ l.text }}</text>
        </svg>
        <span v-if="rowPill(d.row)" class="pill" :style="pillStyle(rowPill(d.row))" data-testid="pill">{{ rowPill(d.row) }}</span>
      </div>
    </div>
    <button
      v-if="fold.folded.length" type="button" class="row fold" :aria-expanded="open" data-testid="picture-fold"
      @click="open = !open"
    >
      <span class="fold-word">{{ open ? $t('home.picture.foldLess') : $t('home.picture.foldMore', { n: fold.folded.length }, fold.folded.length) }}</span>
      <span v-if="!open" class="fold-names">{{ fold.folded.map(l => l.label).join(' · ') }}</span>
    </button>

    <!-- the hours -->
    <div class="row hours" aria-hidden="true">
      <div />
      <div ref="axis" class="chart">
        <svg v-if="W" height="30" :viewBox="`0 0 ${W} 30`">
          <g v-for="tk in ticks" :key="tk.at">
            <text :x="tk.x" y="11" text-anchor="middle">{{ tk.text }}</text>
            <text v-if="tk.day" :x="tk.x" y="25" text-anchor="middle">{{ tk.day }}</text>
          </g>
        </svg>
      </div>
    </div>

    <span v-if="moment" class="cursor" :style="cursorStyle" aria-hidden="true" />
    <span v-if="moment" class="pill time" :style="timeStyle" aria-hidden="true" data-testid="moment">{{ moment.label }}</span>
    <input
      ref="range" class="moment-range sr-only" type="range" :min="-1" :max="slots - 1" step="1" value="-1"
      :aria-label="$t('home.picture.moment')" :aria-valuetext="rangeText" data-testid="moment-range" @input="onRange"
    >
  </div>
</template>

<style scoped>
.picture { --l: 118px; position: relative; touch-action: pan-y; user-select: none; -webkit-user-select: none; cursor: crosshair; }
@media (min-width: 900px) { .picture { --l: 190px; } }
.picture:has(.moment-range:focus-visible) { outline: 2px solid var(--ring); outline-offset: 6px; border-radius: 8px; }
.row { display: grid; grid-template-columns: var(--l) minmax(0, 1fr); column-gap: 10px; align-items: center; padding: 9px 0; border-top: 1px solid var(--border); }
@media (min-width: 900px) { .row { column-gap: 22px; } }
.row:first-child { border-top: 0; }
.row.big { align-items: start; }
.who { min-width: 0; line-height: 1.28; cursor: auto; }
.n { display: block; font-weight: 650; font-size: .95rem; color: inherit; overflow-wrap: anywhere; }
a.n { padding: 2px 0; min-height: 24px; }
a.n:hover { text-decoration: underline; }
a.n:focus-visible { outline: 2px solid var(--ring); outline-offset: 2px; border-radius: 4px; }
a.n i { display: inline-block; width: 9px; height: 9px; border-radius: 3px; margin-right: 6px; background: var(--tone); }
.st { display: block; font-size: 1.02rem; font-variant-numeric: tabular-nums; }
.st em { font-style: normal; font-weight: 650; color: var(--tone); }
.nx { display: block; font-size: .8rem; color: var(--muted-foreground); }
.nx.warn { color: var(--destructive); }
.key { display: block; font-size: .8rem; color: var(--muted-foreground); margin-top: 3px; font-variant-numeric: tabular-nums; }
.key i { display: inline-block; width: 9px; height: 9px; border-radius: 2px; margin-right: 5px; }
.key i.cheap { background: var(--success); }
.key i.left { background: color-mix(in srgb, var(--series-solar) 25%, transparent); }
.key i.line { width: 14px; height: 0; border-radius: 0; border-top: 2px dashed var(--foreground); vertical-align: middle; }
.key i.above { background: var(--destructive); }
.chart { position: relative; min-width: 0; }
svg { display: block; width: 100%; overflow: visible; }
svg text { fill: var(--muted-foreground); font-size: 11.5px; font-variant-numeric: tabular-nums; }
svg .lab { fill: var(--foreground); font-weight: 600; }
.scrub svg .lab { visibility: hidden; }
.grid { stroke: var(--border); }
.grid.zero { stroke: var(--muted-foreground); }
.price-line { fill: none; stroke: var(--series-price); stroke-width: 2; stroke-linejoin: round; }
.price-cheap { fill: none; stroke: var(--success); stroke-width: 4; stroke-linejoin: round; }
.left-area { fill: var(--series-solar); fill-opacity: .2; }
.grid-area { fill: var(--series-cover-grid); }
.above-area { fill: var(--destructive); }
.limit-line { stroke: var(--foreground); stroke-width: 1.5; stroke-dasharray: 6 4; }
.base { stroke: var(--border); stroke-width: 2; }
.base.away { stroke: var(--muted-foreground); stroke-opacity: .6; stroke-dasharray: 5 5; }
.block { fill: var(--tone); }
.block.give { fill-opacity: .5; }
.block.expected { fill-opacity: .15; stroke: var(--tone); stroke-width: 1.5; stroke-dasharray: 4 3; }
.waiting { display: block; color: var(--muted-foreground); font-size: .9rem; }
.hours { border-top: 0; padding: 6px 0 0; }
.fold { width: 100%; text-align: left; min-height: 44px; display: flex; flex-wrap: wrap; gap: 4px 12px; cursor: pointer; }
.fold-word { font-weight: 600; color: var(--primary); }
.fold-names { font-size: .8rem; color: var(--muted-foreground); overflow-wrap: anywhere; min-width: 0; }
.cursor { position: absolute; top: 22px; bottom: 34px; width: 0; border-left: 1.5px solid var(--foreground); pointer-events: none; }
.pill { position: absolute; top: 50%; z-index: 2; pointer-events: none; background: var(--card); color: var(--foreground); border: 1px solid var(--border); box-shadow: 0 1px 6px #0003; border-radius: 8px; padding: 1px 8px; font-size: .84rem; font-weight: 600; white-space: pre; line-height: 1.5; font-variant-numeric: tabular-nums; }
.pill { transform: translateY(-50%); }
.pill.high { top: 6px; transform: none; }
.pill.time { top: -8px; transform: translate(-50%, -100%); background: var(--foreground); color: var(--background); border: 0; border-radius: 99px; padding: 2px 11px; }
@media (prefers-reduced-motion: no-preference) { .pill, .cursor { transition: none; } }
</style>
