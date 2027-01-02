// The next 24 hours on Home as one picture: rows on one time axis (the
// price, the house with what covers it, the batteries together, a line per
// car and heating or cooling device), each a column in front and its chart
// behind.  Pure: the component (components/home/DayPicture.vue) draws what
// these return in pixels of the chart's measured width.  Nothing is summed
// here that the server gives: the house's cover and its shares come from
// /api/timeline/house.
import type { Window } from './dayThreads'
import { t } from '../i18n'
import { fmt } from './format'

const HOUR = 3_600_000
const QUARTER = 15 * 60_000

/** One step of a series: from *at* to *end* (ms), its value. */
export interface Step<T = number> { at: number, end: number, v: T }

/** The steps of timeline rows (``t``, an outlook row's ``hours``) that reach
 *  into the window, each until the next one starts (the last: *stepMs*). */
export function stepsOf<R extends { t: string, hours?: number }, T>(
  rows: R[], w: Window, pick: (r: R) => T | null | undefined, stepMs = QUARTER,
): Step<T>[] {
  const sorted = [...rows].sort((a, b) => Date.parse(a.t) - Date.parse(b.t))
  const out: Step<T>[] = []
  sorted.forEach((r, i) => {
    const v = pick(r)
    if (v == null) return
    const at = Date.parse(r.t)
    const next = sorted[i + 1] ? Date.parse(sorted[i + 1].t) : Infinity
    const end = Math.min(next, at + (r.hours ? r.hours * HOUR : stepMs))
    if (end > w.from && at < w.until) out.push({ at: Math.max(at, w.from), end: Math.min(end, w.until), v })
  })
  return out
}

/** The step a moment lies in (null: none). */
export function stepAt<T>(steps: Step<T>[], ms: number): Step<T> | null {
  return steps.find(s => s.at <= ms && ms < s.end) ?? null
}

// ── scales ──

/** Round steps for an axis from *lo* to *hi*: 1, 2 or 5 times a power of ten,
 *  about *count* of them; the ends are whole steps that hold both values. */
export function niceTicks(lo: number, hi: number, count = 3): number[] {
  if (!(hi > lo)) hi = lo + 1
  const raw = (hi - lo) / count
  const p = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 5, 10].map(m => m * p).find(s => s >= raw) ?? 10 * p
  const from = Math.floor(lo / step + 1e-9) * step
  const to = Math.ceil(hi / step - 1e-9) * step
  const out: number[] = []
  for (let v = from; v <= to + step / 2; v += step) out.push(Math.round(v / step) * step)
  return out
}

/** Round steps for a price axis from *lo* to *hi*: the smallest step (1, 2 or
 *  5 times a power of ten) that keeps the scale to *max* numbers, from the
 *  step at or below the lowest price to the step at or above the highest.
 *  Equal prices get a small range around them. */
export function priceTicks(lo: number, hi: number, max = 6): number[] {
  if (!(hi - lo > 1e-9)) {
    const pad = Math.max(Math.abs(lo) * 0.05, 1e-3)
    lo -= pad
    hi += pad
  }
  const spread = hi - lo
  let p = 10 ** Math.floor(Math.log10(spread / max))
  for (let guard = 0; guard < 40; guard++, p *= 10) {
    for (const m of [1, 2, 5]) {
      const step = m * p
      const from = Math.floor(lo / step + 1e-9)
      const to = Math.ceil(hi / step - 1e-9)
      if (to - from + 1 <= max) {
        const out: number[] = []
        for (let k = from; k <= to; k++) out.push(k * step)
        return out
      }
    }
  }
  return [lo, hi]
}

/** The decimals a scale of round numbers needs to write its step: 5 → 0, 0.5 → 1, 0.02 → 2. */
export function tickDecimals(ticks: number[]): number {
  if (ticks.length < 2) return 0
  const step = Math.abs(ticks[1] - ticks[0])
  return step > 0 ? Math.min(6, Math.max(0, Math.ceil(-Math.log10(step) - 1e-9))) : 0
}

/** The highest price of the cheapest quarter of the time (a step counts
 *  with its length); null when the price does not change. */
export function cheapLimit(steps: Step[]): number | null {
  if (!steps.length) return null
  const prices = steps.map(s => s.v)
  if (Math.max(...prices) - Math.min(...prices) < 1e-9) return null
  const total = steps.reduce((a, s) => a + (s.end - s.at), 0)
  let sum = 0
  let limit = Math.min(...prices)
  for (const s of [...steps].sort((a, b) => a.v - b.v)) {
    if (sum >= total / 4) break
    limit = s.v
    sum += s.end - s.at
  }
  return limit
}

// ── paths ──

/** A pixel value for a path, to a tenth. */
const px = (v: number): string => String(Math.round(v * 10) / 10)

export type X = (ms: number) => number
export type Y = (v: number) => number

/** A step line through *steps* (gaps where a step is missing). */
export function stepLine(steps: Step[], x: X, y: Y): string {
  let d = ''
  let last: number | null = null
  for (const s of steps) {
    const y0 = px(y(s.v))
    d += `${last === s.at ? 'L' : 'M'}${px(x(s.at))} ${y0}L${px(x(s.end))} ${y0}`
    last = s.end
  }
  return d
}

/** The runs of neighbouring steps that meet *keep*, as lists of steps. */
export function runsOf<T>(steps: Step<T>[], keep: (s: Step<T>) => boolean, same: (a: Step<T>, b: Step<T>) => boolean = () => true): Step<T>[][] {
  const out: Step<T>[][] = []
  for (const s of steps) {
    if (!keep(s)) continue
    const run = out[out.length - 1]
    const prev = run?.[run.length - 1]
    if (prev && prev.end === s.at && same(prev, s)) run.push(s)
    else out.push([s])
  }
  return out
}

/** An area between *base* and *top* of each step (the two given per step). */
export function bandPath(steps: Step<[number, number]>[], x: X, y: Y): string {
  let d = ''
  for (const run of runsOf(steps, s => Math.abs(s.v[1] - s.v[0]) > 1e-6)) {
    let up = ''
    let down = ''
    run.forEach((s, i) => {
      const [b, t] = s.v
      up += `${i ? 'L' : 'M'}${px(x(s.at))} ${px(y(t))}L${px(x(s.end))} ${px(y(t))}`
      down = `L${px(x(s.end))} ${px(y(b))}L${px(x(s.at))} ${px(y(b))}` + down
    })
    d += `${up}${down}Z`
  }
  return d
}

// ── the device rows: blocks above the line (takes) and below it (gives) ──

export interface Block {
  d: string
  up: boolean
  at: number
  end: number
  /** The largest power of the block (kW), for its label. */
  peak: number
  /** The energy of the block (kWh): its power over its time. */
  energy: number
}

/** The blocks of a device's power steps (kW, + = takes): a block per run of
 *  one direction, each step as high as its power against the row's largest.
 *  *zero*: the line's y; *up* / *down*: the room above and below it. */
export function blocks(steps: Step[], x: X, zero: number, up: number, down: number): Block[] {
  const maxUp = Math.max(0.01, ...steps.map(s => s.v))
  const maxDown = Math.max(0.01, ...steps.map(s => -s.v))
  return runsOf(steps, s => Math.abs(s.v) >= 0.03, (a, b) => Math.sign(a.v) === Math.sign(b.v)).map((run) => {
    const isUp = run[0].v > 0
    let d = `M${px(x(run[0].at))} ${zero}`
    let peak = 0
    let energy = 0
    for (const s of run) {
      const k = Math.abs(s.v)
      peak = Math.max(peak, k)
      energy += k * (s.end - s.at) / HOUR
      const h = (isUp ? up : down) * (0.3 + 0.7 * k / (isUp ? maxUp : maxDown))
      const yy = px(isUp ? zero - h : zero + h)
      d += `L${px(x(s.at))} ${yy}L${px(x(s.end))} ${yy}`
    }
    d += `L${px(x(run[run.length - 1].end))} ${zero}Z`
    return { d, up: isUp, at: run[0].at, end: run[run.length - 1].end, peak, energy }
  })
}

/** Power in kW as the picture writes it: "800 W", "3.6 kW", "11 kW". */
export function kwText(kw: number): string {
  const k = Math.abs(kw)
  return k < 0.995 ? `${fmt(Math.round(k * 1000), 0)} W` : `${fmt(k, k >= 9.95 ? 0 : 1)} kW`
}

/** A value written beside its block: where it sits (px) and on which side. */
export interface BlockLabel { x: number, up: boolean, text: string, width: number }

/** The width a label takes, in px (the picture's small bold figures). */
export const labelWidth = (text: string): number => text.length * 6.6 + 6

/** Which blocks get a value, and where.  Above the line (charging) and below
 *  it (discharging) are decided apart: each side takes its blocks with the
 *  most energy first and skips one whose value would touch one already placed
 *  on that side.  A block narrower than *minPx*, or with less than *minShare*
 *  of the largest energy on its own side unless it is at least *widePx* wide
 *  (clearly visible), is too small to need one (dragging shows it).
 *  Values stay inside 0..*width*.  Returned in time order. */
export function placeLabels(bl: Block[], x: X, width: number, minPx = 10, minShare = 0.1, gap = 4, widePx = 30): BlockLabel[] {
  const top = { up: 0, down: 0 }
  for (const b of bl) top[b.up ? 'up' : 'down'] = Math.max(top[b.up ? 'up' : 'down'], b.energy)
  const placed: BlockLabel[] = []
  for (const b of [...bl].sort((a, c) => c.energy - a.energy)) {
    const px = x(b.end) - x(b.at)
    if (px < minPx || (px < widePx && b.energy < top[b.up ? 'up' : 'down'] * minShare)) continue
    const text = kwText(b.peak)
    const w = labelWidth(text)
    if (w > width) continue
    const cx = Math.min(Math.max(x((b.at + b.end) / 2), w / 2), width - w / 2)
    if (placed.some(p => p.up === b.up && Math.abs(p.x - cx) < (p.width + w) / 2 + gap)) continue
    placed.push({ x: cx, up: b.up, text, width: w })
  }
  return placed.sort((a, c) => a.x - c.x)
}

/** Where a value pill goes beside the line at *cx*: right of it while it
 *  fits, else left of it (px from the left of the picture). */
export function pillLeft(cx: number, width: number, right: number, gap = 8): number {
  return cx + gap + width > right ? Math.max(0, cx - gap - width) : cx + gap
}

// ── words ──

/** What a device row does: takes energy (a battery or car charges), gives
 *  it (a battery powers the house), heats or cools. */
export type RowKind = 'battery' | 'car' | 'heating' | 'cooling' | 'guest'

/** What comes next in a row's plan, from its power steps: "charging until
 *  11:30" while a block holds now, else the next block's start ("charges
 *  tomorrow 03:30"); *expected*: a car that is not plugged in (its charging
 *  is expected, not planned for sure).  null: nothing in the window. */
export function nextWords(kind: RowKind, steps: Step[], w: Window, when: (ms: number) => string, expected = false): string | null {
  const runs = runsOf(steps, s => Math.abs(s.v) >= 0.03, (a, b) => Math.sign(a.v) === Math.sign(b.v))
  if (!runs.length) return null
  const run = runs[0]
  const giving = (r: Step[]) => r[0].v < 0
  const now = run[0].at <= w.from + 60_000
  const at = now ? run[run.length - 1].end : run[0].at
  if (expected) return t('home.picture.next.expected', { at: when(run[0].at) })
  const key = kind === 'cooling' ? (now ? 'coolingUntil' : 'cools')
    : kind === 'heating' ? (now ? 'heatingUntil' : 'heats')
      : giving(run) ? (now ? 'givingUntil' : 'gives')
        : (now ? 'chargingUntil' : 'charges')
  return t(`home.picture.next.${key}`, { at: when(at) })
}

/** What a device row does at a moment, in words: "charges 3.6 kW", "gives
 *  420 W", "rests", "cools"; with its level when there is one ("· 92 %"). */
export function atWords(kind: RowKind, kw: number | null, level: string | null, opts: { away?: boolean, expected?: boolean } = {}): string {
  const on = kw != null && Math.abs(kw) >= 0.03
  const what = kind === 'cooling' || kind === 'heating'
    ? t(`home.picture.at.${on ? (kind === 'cooling' ? 'cools' : 'heats') : 'off'}`)
    : on && opts.expected ? t('home.picture.at.expected', { power: kwText(kw as number) })
      : on ? t(`home.picture.at.${(kw as number) > 0 ? 'charges' : 'gives'}`, { power: kwText(kw as number) })
        : opts.away ? t('home.picture.at.away') : t('home.picture.at.rests')
  return level && !(opts.away && !on) ? t('home.picture.at.with', { what, level }) : what
}

/** Which rows are shown and which fold into one: with more than *above*
 *  rows, those that rest now and have nothing in the window. */
export function foldRows<T extends { steps: Step[], active: boolean }>(rows: T[], above = 8): { shown: T[], folded: T[] } {
  if (rows.length <= above) return { shown: rows, folded: [] }
  const shown: T[] = []
  const folded: T[] = []
  for (const r of rows) (r.active || r.steps.some(s => Math.abs(s.v) >= 0.03) ? shown : folded).push(r)
  return folded.length > 1 ? { shown, folded } : { shown: rows, folded: [] }
}

// ── a power charge: the grid's line and what goes above it ──

/** What the power charges of the grid connection say about the status. */
export interface PowerChargeLimits {
  month_peak_kw: number
  thresholds: { threshold_kw: number }[]
  peaks: { minimum_kw: number }[]
}

/** The line the grid should stay below: a threshold ("limit") or this
 *  month's peak so far, at least the tariff's minimum ("peak"); with both
 *  kinds, the lower one.  Null without a power charge. */
export function gridLine(pc: PowerChargeLimits | null | undefined): { kind: 'limit' | 'peak', kw: number } | null {
  if (!pc) return null
  const lines: { kind: 'limit' | 'peak', kw: number }[] = []
  if (pc.thresholds.length) lines.push({ kind: 'limit', kw: Math.min(...pc.thresholds.map(th => th.threshold_kw)) })
  if (pc.peaks.length) lines.push({ kind: 'peak', kw: Math.max(pc.month_peak_kw ?? 0, ...pc.peaks.map(p => p.minimum_kw ?? 0)) })
  if (!lines.length) return null
  return lines.reduce((a, b) => (b.kw < a.kw ? b : a))
}

/** What the grid draws above *kw* per step (kW), only the steps that do
 *  (by more than a few watts, so a grid that sits on the line is not red). */
export function aboveLine(grid: Step[], kw: number): Step[] {
  return grid.filter(s => s.v - kw > 0.005).map(s => ({ ...s, v: s.v - kw }))
}
