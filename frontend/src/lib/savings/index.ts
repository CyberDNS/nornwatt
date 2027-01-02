// The words and shapes of the saved figure (server: core/savings.saved_series,
// /api/savings `figures`, /api/savings/timeline): how a figure reads, what
// each held-for-later lane means and how its open money reads, and the
// change bars of the timeline.  Every figure comes from the server.
import { phrase, t } from '../../i18n'
import { addDays, startOfDay, zoneOffset } from '../regional'
import { daysFrom, fmt, fmtDateTime, fmtSigned, fmtTime, fmtWeekday, shownUnit, toShownDiff } from '../format'
import { fmtMoney, minorUnit, roundsToZero } from '../money'

/** Within this much of zero (ten minor units: 0.10 €, 10 Ft) a figure reads "about even". */
export const evenWithin = (): number => 10 * minorUnit()

export type Tone = 'gain' | 'loss' | 'even'

/** A saved figure in words: "+3.20 €", "−1.10 €" or "about even". */
export function savedWords(v: number | null | undefined): { text: string, tone: Tone | null } {
  if (v == null) return { text: '—', tone: null }
  if (Math.abs(v) <= evenWithin()) return { text: t('savings.figure.aboutEven'), tone: 'even' }
  return { text: fmtMoney(v, true), tone: v > 0 ? 'gain' : 'loss' }
}

/** A saved figure for a figure or a table cell: within ten minor units of zero the
 *  amount plainly in the neutral colour ("0.04 €"), as a phrase does not fit
 *  a narrow column. */
export function figureWords(v: number | null | undefined): { text: string, tone: Tone | null } {
  const w = savedWords(v)
  return w.tone === 'even' ? { text: fmtMoney(v as number), tone: 'even' } : w
}

/** Whether a saved figure has a measurement behind it (server:
 *  core/savings.measurement): none in its window, the profile's first day,
 *  or a result. */
export type FigureState = 'not_measured' | 'measuring' | 'measured'

/** A saved figure in words with its measurement state: "Not measured yet",
 *  "Measuring since 31/12 14:45" (the profile's first day), else the amount or
 *  "about even" (`savedWords`).  *compact* (a narrow column, a card): those
 *  two states as a dash with the words as `hint` (behind an "i"), a result as
 *  `figureWords`.  Planned figures do not come here. */
export function measuredWords(
  v: number | null | undefined, state: FigureState | null | undefined,
  since?: string | null, compact = false,
): { text: string, tone: Tone | null, hint: string | null } {
  const words = state === 'not_measured' ? t('savings.figure.notMeasured')
    : state === 'measuring' && since ? t('savings.figure.measuringSince', { at: fmtDateTime(since) })
    : null
  if (words) return compact ? { text: '—', tone: null, hint: words } : { text: words, tone: null, hint: null }
  return { ...(compact ? figureWords(v) : savedWords(v)), hint: null }
}

/** A "Held for later" amount as words: a dash with the reason behind an "i" while
 *  its group is not measured yet or still measuring (the amount would be a
 *  guess), else the amount as money. */
export function heldAmountWords(
  v: number | null | undefined, state: FigureState | null | undefined, since?: string | null,
): { text: string, hint: string | null } {
  const w = measuredWords(v, state, since, true)
  if (w.hint) return { text: w.text, hint: w.hint }
  return { text: v == null ? '—' : fmtMoney(v, true), hint: null }
}

/** Whether a figure has a measured result (not waiting, not still measuring). */
export const isMeasured = (state: FigureState | null | undefined): boolean =>
  state !== 'not_measured' && state !== 'measuring'

/** One line for several figures (today, 3, 7 days) while none of them has a
 *  measured result and all say the same: "Measuring since 31/12 14:45" or
 *  "Not measured yet"; null as soon as one has a result. */
export function waitWords(figures: { saved: number | null, state?: FigureState, since?: string | null }[]): string | null {
  if (!figures.length || figures.some(f => f.state !== 'not_measured' && f.state !== 'measuring')) return null
  const words = figures.map(f => measuredWords(f.saved, f.state, f.since).text)
  return words.every(w => w === words[0]) ? words[0] : null
}

/** The CSS class of a figure's tone (`ok` / `bad`, as gainClass). */
export function toneClass(tone: Tone | null): string {
  return tone === 'gain' ? 'ok' : tone === 'loss' ? 'bad' : ''
}

/** The open money of one group (`held_by_group`): what one house paid
 *  ahead of the other (in the currency, > 0: the real house paid first), for how many kWh
 *  (< 0: the real house is behind), a device's difference in its own unit and
 *  since when. */
export interface Open { kind: LaneKind, open: number, kwh: number, cost: number, delta?: number | null, since?: string | null }

/** One window's figure as the server gives it (`/api/savings` `figures`):
 *  the settled saving and, beside it, never in it, the money still open. */
export interface Figure {
  days: number
  start: string
  /** null: nothing measured in the window (`state` not_measured). */
  saved: number | null
  state?: FigureState
  /** The profile's first slot. */
  since?: string | null
  open: number
  open_by_kind: Record<LaneKind, number>
  held_by_group?: Record<string, Open>
  by_group: Record<string, number | null>
  group_states?: Record<string, FigureState>
  /** The requested window (`window`): what it cost the house without Nornwatt,
   *  the saving's share of that (null while it is zero or below), and the saving
   *  from the window's start to the end of each local day. */
  cost?: number | null
  share?: number | null
  curve?: { date: string, saved: number }[]
}

/** The windows' names: today, the last 3 and 7 days. */
export function windowName(days: number): string {
  return days === 1 ? t('savings.window.today') : t('savings.window.days', { n: fmt(days) }, days)
}

/** A window's heading: "Today", "Last 3 days". */
export function windowTitle(days: number): string {
  return days === 1 ? t('savings.window.todayTitle') : t('savings.window.last', { n: fmt(days) }, days)
}

/** A group of the savings accounting (`/api/savings` `groups`). */
export interface Group {
  id: string
  kind?: string
  label: string
  /** A car's group (kind 'car'): the car. */
  vehicle_id?: string | null
  /** A device's own unit (°C), for the difference it is ahead or behind. */
  unit?: string | null
  /** The saving is net of battery wear. */
  wear?: boolean
  /** What its devices do in the comparison profile shown. */
  baseline?: { device_id: string, label: string, text: string }[]
}

// ── The held-for-later lanes ────────────────────────────────────────────────

export type LaneKind = 'batteries' | 'car' | 'device'

interface LaneText { title: string, info: string }

/** The lanes: all "Held for later", each says in two or three sentences
 *  what it holds.  A lane shows money: what one house paid before the other
 *  for energy it holds; it is booked as saved once the other house buys or
 *  uses its kWh, or the held energy loses its use. */
export const LANES: Record<LaneKind, LaneText> = {
  batteries: {
    get title() { return t('savings.lanes.batteries.title') },
    get info() { return t('savings.lanes.batteries.info') },
  },
  car: {
    get title() { return t('savings.lanes.car.title') },
    get info() { return t('savings.lanes.car.info') },
  },
  device: {
    get title() { return t('savings.lanes.device.title') },
    get info() { return t('savings.lanes.device.info') },
  },
}

/** A lane's name: "Held for later: batteries". */
export function laneTitle(kind: LaneKind): string {
  return LANES[kind].title
}

/** A lane series of the timeline (`lanes[].series[]`), per step: the open
 *  money, the kWh it waits for, a device's difference in its own unit
 *  and since when (ISO, null when nothing is open). */
export interface LaneSeries {
  id: string
  label: string
  unit?: string | null
  open: number[]
  kwh: number[]
  delta?: (number | null)[]
  since?: (string | null)[]
}

/** A lane of the timeline: its kind, its total open money per step and its series. */
export interface Lane { kind: LaneKind, open: number[], series: LaneSeries[] }

/** A number with its sign, a real minus and *digits* decimals. */
export function signed(v: number, digits: number): string {
  return fmtSigned(v, digits)
}

/** The value a lane shows at "now": the money open in it. */
export function nowLabel(lane: Lane): string {
  return fmtMoney(lane.open.at(-1) ?? 0, true)
}

/** Below this (kWh) nothing is open; money: what rounds to zero. */
const OPEN_EMPTY = 0.005

/** Since when, briefly: "since 13:15" today, "since Mon 13:15" before. */
export function sinceWords(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return ''
  const at = new Date(iso)
  if (daysFrom(at, now) === 0) return t('savings.held.sinceTime', { time: fmtTime(at) })
  return t('savings.held.sinceDayTime', { weekday: fmtWeekday(at), time: fmtTime(at) })
}

/** The crosshair's words for one series at step *k*: "Car 1.20 € paid ahead
 *  · 6.0 kWh · since 13:15"; a device adds its difference in its own unit.
 *  Nothing open: "Car nothing open".  No forecast in it. */
export function openWords(s: LaneSeries, k: number, name: string = s.label, now?: Date): string {
  return heldWords(s, name, now)(k)
}

/** openWords of *s* for any step: the texts translated once, each "since"
 *  worded once, for a chart's label at every point. */
export function heldWords(s: LaneSeries, name: string = s.label, now?: Date): (k: number) => string {
  const nothing = t('savings.held.nothingOpen', { name })
  const ahead = phrase('savings.held.paidAhead', 'amount', { name })
  const aheadWithout = phrase('savings.held.paidAheadWithout', 'amount', { name })
  const unit = shownUnit(s.unit)
  const sinces = new Map<string, string>()
  const since = (iso: string | null | undefined) => {
    if (!iso) return ''
    let out = sinces.get(iso)
    if (out == null) sinces.set(iso, out = sinceWords(iso, now))
    return out
  }
  return (k) => {
    const open = s.open[k] ?? 0
    const kwh = s.kwh[k] ?? 0
    if (roundsToZero(open) && Math.abs(kwh) < OPEN_EMPTY) return nothing
    // Who paid first (> 0: the real house).
    const amount = fmtMoney(Math.abs(open))
    const parts = [open >= 0 ? ahead(amount) : aheadWithout(amount), `${signed(kwh, 1)} kWh`]
    const delta = s.delta?.[k]
    if (delta != null) parts.push(`${signed(toShownDiff(s.unit, delta), 1)} ${unit}`.trim())
    const words = since(s.since?.[k])
    if (words) parts.push(words)
    return parts.join(' · ')
  }
}

// ── The change bars ─────────────────────────────────────────────────────────

/** At most this span (ms) shows a bar per hour, else per day. */
export const HOURLY_MAX_MS = 2 * 86_400_000

export interface Bar { start: Date, end: Date, change: number, plan: boolean }

const HOUR_MS = 3_600_000

/** The start of the installation's hour or day that *t* is in. */
function bucketStart(t: Date, hourly: boolean): Date {
  if (!hourly) return startOfDay(t)
  const ms = t.getTime()
  const wall = ms + zoneOffset(ms)
  return new Date(ms - (((wall % HOUR_MS) + HOUR_MS) % HOUR_MS))
}

/** The change of the saved line per local hour (*hourly*) or day, from the
 *  line's points (end of each step, ISO; the first is where it starts)
 *  and, where given, those of a forecast after them (a bar that reaches
 *  into it is marked).  The bars add up to the line's change. */
export function changeBars(
  t: string[], saved: number[], planT: string[] = [], planSaved: number[] = [], hourly = false,
): Bar[] {
  const points = [
    ...t.map((x, i) => ({ t: new Date(x), v: saved[i], plan: false })),
    ...planT.map((x, i) => ({ t: new Date(x), v: planSaved[i], plan: true })),
  ]
  const bars: Bar[] = []
  if (!points.length) return bars
  let before = points[0].v
  let current: Bar | null = null
  for (const p of points.slice(1)) {
    // A step ending on the hour (or midnight) belongs to the bucket before.
    const start = bucketStart(new Date(p.t.getTime() - 1), hourly)
    if (!current || current.start.getTime() !== start.getTime()) {
      if (current) bars.push(current)
      const end = hourly ? new Date(start.getTime() + HOUR_MS) : addDays(start, 1)
      current = { start, end, change: 0, plan: false }
    }
    current.change += p.v - before
    current.plan = current.plan || p.plan
    before = p.v
  }
  if (current) bars.push(current)
  return bars
}

/** Whether a span of time (ms) shows the bars per hour. */
export function hourlyFor(spanMs: number): boolean {
  return spanMs <= HOURLY_MAX_MS
}

/** A line cut at zero into its part above and its part below (null where
 *  it is on the other side), with the crossing points added to both, so
 *  each can have its colour.  *x* in ms. */
export function splitAtZero(x: number[], y: number[]): { x: number[], above: (number | null)[], below: (number | null)[] } {
  const ox: number[] = []
  const above: (number | null)[] = []
  const below: (number | null)[] = []
  for (let i = 0; i < x.length; i++) {
    if (i > 0 && (y[i - 1] < 0) !== (y[i] < 0) && y[i - 1] !== 0 && y[i] !== 0) {
      const f = y[i - 1] / (y[i - 1] - y[i])
      ox.push(x[i - 1] + f * (x[i] - x[i - 1]))
      above.push(0)
      below.push(0)
    }
    ox.push(x[i])
    above.push(y[i] >= 0 ? y[i] : null)
    below.push(y[i] <= 0 ? y[i] : null)
  }
  return { x: ox, above, below }
}
