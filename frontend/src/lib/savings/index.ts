// The words and shapes of the saved figure (server: core/savings.saved_series,
// /api/savings `figures`, /api/savings/timeline): how a figure reads, what
// each held-for-later lane means and how its open money reads, and the
// change bars of the timeline.  Every figure comes from the server.
import { addDays, startOfDay, zoneOffset } from '../regional'
import { daysFrom, fmt, fmtEur, fmtSigned, fmtTime, fmtWeekday, shownUnit, toShownDiff } from '../format'

/** Within this much of zero (€) a figure reads "about even". */
export const EVEN_EUR = 0.10

export type Tone = 'gain' | 'loss' | 'even'

/** A saved figure in words: "+3.20 €", "−1.10 €" or "about even". */
export function savedWords(v: number | null | undefined): { text: string, tone: Tone | null } {
  if (v == null) return { text: '—', tone: null }
  if (Math.abs(v) <= EVEN_EUR) return { text: 'about even', tone: 'even' }
  return { text: fmtEur(v, true), tone: v > 0 ? 'gain' : 'loss' }
}

/** A saved figure for a figure or a table cell: within 10 cents of zero the
 *  amount plainly in the neutral colour ("0.04 €"), as a phrase does not fit
 *  a narrow column. */
export function figureWords(v: number | null | undefined): { text: string, tone: Tone | null } {
  const w = savedWords(v)
  return w.tone === 'even' ? { text: fmtEur(v as number), tone: 'even' } : w
}

/** The CSS class of a figure's tone (`ok` / `bad`, as gainClass). */
export function toneClass(tone: Tone | null): string {
  return tone === 'gain' ? 'ok' : tone === 'loss' ? 'bad' : ''
}

/** The open money of one group (`held_by_group`): what one house paid
 *  ahead of the other (€, > 0: the real house paid first), for how many kWh
 *  (< 0: the real house is behind), a device's difference in its own unit and
 *  since when. */
export interface Open { kind: LaneKind, eur: number, kwh: number, cost_eur: number, delta?: number | null, since?: string | null }

/** One window's figure as the server gives it (`/api/savings` `figures`):
 *  the settled saving and, beside it, never in it, the money still open. */
export interface Figure {
  days: number
  start: string
  saved: number
  open: number
  open_by_kind: Record<LaneKind, number>
  held_by_group?: Record<string, Open>
  by_group: Record<string, number>
}

/** The windows' names: today, the last 3 and 7 days. */
export function windowName(days: number): string {
  return days === 1 ? 'today' : `${days} days`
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
    title: 'Held for later: batteries',
    info: 'Money paid before the house without Nornwatt for energy the batteries still hold. It counts as saved '
      + 'once that energy is used and the other house buys its kWh, or when it loses its use. Below zero: the '
      + 'house without Nornwatt paid first.',
  },
  car: {
    title: 'Held for later: cars',
    info: 'Money paid for energy a car got earlier than without Nornwatt. It counts as saved once the car '
      + 'without Nornwatt charges it too, or as a loss when it is not needed. Below zero: the car is behind.',
  },
  device: {
    title: 'Held for later: heating & cooling',
    info: 'Money paid for the head start of a heating or cooling device over the same device on its own '
      + 'thermostat. It counts as saved once the other one catches up. Below zero: the device is behind.',
  },
}

/** A lane's name: "Held for later: batteries". */
export function laneTitle(kind: LaneKind): string {
  return LANES[kind].title
}

/** The tick format of the € axis: whole euros once it spans 2 € or more. */
export function eurTickFormat(values: (number | null | undefined)[]): string {
  const known = values.filter((v): v is number => v != null && Number.isFinite(v))
  if (!known.length) return '.2f'
  return Math.max(0, ...known) - Math.min(0, ...known) >= 2 ? ',.0f' : '.2f'
}

/** A lane series of the timeline (`lanes[].series[]`), per step: the open
 *  money (€), the kWh it waits for, a device's difference in its own unit
 *  and since when (ISO, null when nothing is open). */
export interface LaneSeries {
  id: string
  label: string
  unit?: string | null
  eur: number[]
  kwh: number[]
  delta?: (number | null)[]
  since?: (string | null)[]
}

/** A lane of the timeline: its kind, its total open money per step and its series. */
export interface Lane { kind: LaneKind, eur: number[], series: LaneSeries[] }

/** A number with its sign, a real minus and *digits* decimals. */
export function signed(v: number, digits: number): string {
  return fmtSigned(v, digits)
}

/** The value a lane shows at "now": the money open in it. */
export function nowLabel(lane: Lane): string {
  return `${signed(lane.eur.at(-1) ?? 0, 2)} €`
}

/** Who paid first, in the crosshair's words (> 0: the real house). */
export const PAID_FIRST = { real: 'paid ahead', uncontrolled: 'paid ahead without Nornwatt' }

/** Below this (€ and kWh) nothing is open. */
const OPEN_EMPTY = 0.005

/** Since when, briefly: "since 13:15" today, "since Mon 13:15" before. */
export function sinceWords(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return ''
  const t = new Date(iso)
  if (daysFrom(t, now) === 0) return `since ${fmtTime(t)}`
  return `since ${fmtWeekday(t)} ${fmtTime(t)}`
}

/** The crosshair's words for one series at step *k*: "Car 1.20 € paid ahead
 *  · 6.0 kWh · since 13:15"; a device adds its difference in its own unit.
 *  Nothing open: "Car nothing open".  No forecast in it. */
export function openWords(s: LaneSeries, k: number, name: string = s.label, now?: Date): string {
  const eur = s.eur[k] ?? 0
  const kwh = s.kwh[k] ?? 0
  if (Math.abs(eur) < OPEN_EMPTY && Math.abs(kwh) < OPEN_EMPTY) return `${name} nothing open`
  const who = eur >= 0 ? PAID_FIRST.real : PAID_FIRST.uncontrolled
  const parts = [`${name} ${fmt(Math.abs(eur), 2)} € ${who}`, `${signed(kwh, 1)} kWh`]
  const delta = s.delta?.[k]
  if (delta != null) parts.push(`${signed(toShownDiff(s.unit, delta), 1)} ${shownUnit(s.unit)}`.trim())
  const since = sinceWords(s.since?.[k], now)
  if (since) parts.push(since)
  return parts.join(' · ')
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
