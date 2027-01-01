// The next 24 hours on Home: the price as bars and, under it, one line per
// device the plan controls.  A line is flat while the device rests, has a
// block above it while the device takes energy and a paler one below while
// it gives energy.  Pure: the component (components/home/DayThreads.vue)
// only draws what these return, in per cent of the window's width.
import type { PlanStep } from '../api'
import { activity } from './deviceNow'
import { wallOf } from './regional'

export const WINDOW_HOURS = 24
/** More lines than this and the resting ones fold into one row. */
export const FOLD_ABOVE = 8

const HOUR = 3_600_000
const QUARTER = 15 * 60_000

export interface Window { from: number, until: number }

export const windowFrom = (now: number, hours = WINDOW_HOURS): Window => ({ from: now, until: now + hours * HOUR })

/** Where a moment lies in the window, 0..100. */
export const xOf = (w: Window, ms: number): number =>
  Math.min(Math.max((ms - w.from) / (w.until - w.from), 0), 1) * 100

// ── the price ──

export interface PricePoint { at: number, price: number, end: number }
export interface PriceBar { left: number, width: number, bottom: number, height: number, cheap: boolean, negative: boolean }
export interface PriceLine {
  /** The price now (null without one). */
  now: PricePoint | null
  /** The cheapest step in the window (the first of equal ones). */
  cheapest: PricePoint | null
  /** The price does not change (a fixed tariff): no bars, no cheapest time. */
  fixed: boolean
  bars: PriceBar[]
  /** Where the zero line is, in per cent of the height from the bottom (0 without negative prices). */
  zero: number
}

/** The points of the window from a timeline's rows (``t``, ``price``, an
 *  outlook row's ``hours``): each until the next one starts. */
export function pricePoints(rows: { t: string, price?: number | null, hours?: number }[], w: Window): PricePoint[] {
  const all = rows.filter(r => r.price != null).map(r => ({ at: Date.parse(r.t), price: r.price as number, hours: r.hours }))
    .sort((a, b) => a.at - b.at)
  return all.map((p, i) => ({ at: p.at, price: p.price, end: all[i + 1]?.at ?? p.at + (p.hours ? p.hours * HOUR : QUARTER) }))
    .filter(p => p.end > w.from && p.at < w.until)
}

/** The price over the window.  *variable*: the tariff says its price changes
 *  (false: fixed, whatever the series says). */
export function priceLine(points: PricePoint[], w: Window, variable = true): PriceLine {
  // Only a step that covers the present moment: never one that starts later.
  const now = points.find(p => p.at <= w.from && p.end > w.from) ?? null
  if (!points.length) return { now: null, cheapest: null, fixed: !variable, bars: [], zero: 0 }
  const prices = points.map(p => p.price)
  const lo = Math.min(...prices)
  const hi = Math.max(...prices)
  if (!variable || hi - lo < 1e-9) return { now, cheapest: null, fixed: true, bars: [], zero: 0 }
  const cheapest = points.reduce((a, b) => (b.price < a.price ? b : a))
  // The cheapest quarter of the steps, by time: a step counts with its length.
  const byPrice = [...points].sort((a, b) => a.price - b.price)
  const total = points.reduce((a, p) => a + (p.end - p.at), 0)
  let sum = 0
  let cheap = byPrice[0].price
  for (const p of byPrice) {
    if (sum >= total / 4) break
    cheap = p.price
    sum += p.end - p.at
  }
  // Without negative prices the bars show the swing (a floor keeps the
  // cheapest visible); with them, every bar starts at the zero line.
  const negative = lo < 0
  const zero = negative ? (-lo / (hi - lo)) * 100 : 0
  const bars = points.map((p) => {
    const left = xOf(w, p.at)
    const width = xOf(w, p.end) - left
    if (!negative) return { left, width, bottom: 0, height: 22 + 78 * (p.price - lo) / (hi - lo), cheap: p.price <= cheap, negative: false }
    const h = (Math.abs(p.price) / (hi - lo)) * 100
    return { left, width, bottom: p.price < 0 ? zero - h : zero, height: h, cheap: p.price <= cheap, negative: p.price < 0 }
  })
  return { now, cheapest, fixed: false, bars, zero }
}

// ── the hours ──

export interface Tick { left: number, hour: number, at: number }

/** The full hours of the window whose clock hour (in the installation's
 *  zone) is a multiple of *every*: right on the days the clock changes, as
 *  the hours are counted on the real time and named by the wall clock. */
export function hourTicks(w: Window, every = 6, zone?: string): Tick[] {
  const out: Tick[] = []
  for (let at = Math.ceil(w.from / HOUR) * HOUR; at <= w.until; at += HOUR) {
    const wall = zone ? wallOf(at, zone) : wallOf(at)
    if (wall.min === 0 && wall.h % every === 0 && at > w.from) out.push({ left: xOf(w, at), hour: wall.h, at })
  }
  return out
}

// ── the lines ──

export interface Run {
  left: number
  width: number
  /** Takes energy (above the line), else gives it (below). */
  up: boolean
  /** Of the line's height, 0..100: how much power, against the device's most. */
  height: number
  /** A car that is not plugged in: the charging the plan expects once it is back. */
  expected: boolean
  at: number
  end: number
}

/** The blocks of a device's plan steps in the window.  *maxKw*: the power a
 *  full block stands for (the device's rating; else its largest step).
 *  *expected*: the car is not plugged in. */
export function planRuns(steps: PlanStep[], w: Window, opts: { maxKw?: number | null, expected?: boolean, stepMinutes?: number } = {}): Run[] {
  const sorted = [...steps].sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts))
  const step = (opts.stepMinutes ?? guessStep(sorted)) * 60_000
  const largest = Math.max(0, ...sorted.map(s => Math.abs(s.planned_kw ?? 0)))
  const max = Math.max(opts.maxKw ?? 0, largest, 0.1)
  const runs: Run[] = []
  sorted.forEach((s, i) => {
    const kind = activity(s.mode)
    const kw = Math.abs(s.planned_kw ?? 0)
    if (kind === 'off' || kw < 0.0005) return
    const at = Date.parse(s.ts)
    const end = Math.min(i + 1 < sorted.length ? Date.parse(sorted[i + 1].ts) : at + step, at + step)
    if (end <= w.from || at >= w.until) return
    const up = kind !== 'giving'
    const height = 25 + 75 * Math.sqrt(kw / max)
    const last = runs[runs.length - 1]
    // Neighbouring steps of the same kind and height are one block.
    if (last && last.up === up && Math.abs(last.end - at) < 1000 && Math.abs(last.height - height) < 0.5) {
      last.end = end
      last.width = xOf(w, end) - last.left
      return
    }
    const left = xOf(w, Math.max(at, w.from))
    runs.push({ left, width: xOf(w, end) - left, up, height, expected: !!opts.expected, at: Math.max(at, w.from), end })
  })
  return runs
}

function guessStep(sorted: PlanStep[]): number {
  if (sorted.length < 2) return 15
  const d = (Date.parse(sorted[1].ts) - Date.parse(sorted[0].ts)) / 60_000
  return d > 0 ? d : 15
}

/** Which lines are shown and which fold into one row: with more than
 *  *above* lines, those that rest now and have nothing planned. */
export function foldLines<T extends { runs: Run[], active: boolean }>(lines: T[], above = FOLD_ABOVE): { shown: T[], folded: T[] } {
  if (lines.length <= above) return { shown: lines, folded: [] }
  const shown: T[] = []
  const folded: T[] = []
  for (const l of lines) (l.runs.length || l.active ? shown : folded).push(l)
  return folded.length > 1 ? { shown, folded } : { shown: lines, folded: [] }
}
