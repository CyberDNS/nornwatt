// The words and shapes of the saved figure (server: core/savings.saved_series,
// /api/savings `figures`, /api/savings/timeline): how a figure reads, the
// what each held-for-later lane means, and the change bars of the timeline.
import { fmtEur } from '../format'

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

/** One window's figure as the server gives it (`/api/savings` `figures`). */
export interface Figure {
  days: number
  start: string
  saved: number
  booked: number
  expected_change: number
  expected: number
  held_kwh: Record<string, number>
  held_by_group?: Record<string, { kwh: number, expected: number, delta?: number }>
  by_group: Record<string, number>
}

/** The windows' names: today, the last 3 and 7 days. */
export function windowName(days: number): string {
  return days === 1 ? 'today' : `${days} days`
}

/** A group of the savings accounting (`/api/savings` `groups`). */
export interface Group { id: string, kind?: string, label: string }

// ── The held-for-later lanes ────────────────────────────────────────────────

export type LaneKind = 'batteries' | 'car' | 'device'

interface LaneText { title: string, info: string }

/** The lanes: all "Held for later", each says in two or three sentences
 *  what it holds. */
export const LANES: Record<LaneKind, LaneText> = {
  batteries: {
    title: 'Held for later: batteries',
    info: 'Energy in the batteries beyond what they would hold without Nornwatt. It is paid for already; '
      + 'without Nornwatt the house would still have to buy it. Below zero: the batteries hold less.',
  },
  car: {
    title: 'Held for later: cars',
    info: 'Energy each car got earlier than it would have without Nornwatt. '
      + 'Below zero: the car is behind and still has to charge it.',
  },
  device: {
    title: 'Held for later: heating & cooling',
    info: 'How far a heating or cooling device is ahead of the same device on its own thermostat, in the kWh '
      + 'that head start is worth; next to it the difference in the device\'s own unit. '
      + 'Below zero: the device is behind and has to catch up.',
  },
}

/** A lane's name: "Held for later: batteries". */
export function laneTitle(kind: LaneKind): string {
  return LANES[kind].title
}

/** The colour of the *index*-th series of a lane: the kind's own for the
 *  first, the next of *palette* for each further car. */
export function laneColour(kind: LaneKind, index: number, own: string, palette: string[]): string {
  return kind === 'car' && index > 0 ? palette[(index + 2) % palette.length] : own
}

/** The tick format of the € axis: whole euros once it spans 2 € or more. */
export function eurTickFormat(values: (number | null | undefined)[]): string {
  const known = values.filter((v): v is number => v != null && Number.isFinite(v))
  if (!known.length) return '.2f'
  return Math.max(0, ...known) - Math.min(0, ...known) >= 2 ? ',.0f' : '.2f'
}

/** A lane series of the timeline (`lanes[].series[]`). */
export interface LaneSeries {
  id: string
  label: string
  unit?: string | null
  kwh: number[]
  plan_kwh: number[]
  delta?: (number | null)[]
  plan_delta?: (number | null)[]
}

/** A number with its sign, a real minus and *digits* decimals. */
export function signed(v: number, digits: number): string {
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(digits)}`
}

/** The value a lane shows at "now": its kWh, for heating & cooling also the
 *  device's own difference when the lane holds one device. */
export function nowLabel(kind: LaneKind, series: LaneSeries[]): string {
  const kwh = series.reduce((a, s) => a + (s.kwh.at(-1) ?? 0), 0)
  const text = `${signed(kwh, Math.abs(kwh) < 10 ? 1 : 0)} kWh`
  if (kind !== 'device' || series.length !== 1) return text
  const delta = series[0].delta?.at(-1)
  return delta == null ? text : `${text} · ${signed(delta, 1)} ${series[0].unit ?? ''}`.trim()
}

// ── The change bars ─────────────────────────────────────────────────────────

/** At most this span (ms) shows a bar per hour, else per day. */
export const HOURLY_MAX_MS = 2 * 86_400_000

export interface Bar { start: Date, end: Date, change: number, plan: boolean }

function bucketStart(t: Date, hourly: boolean): Date {
  return hourly
    ? new Date(t.getFullYear(), t.getMonth(), t.getDate(), t.getHours())
    : new Date(t.getFullYear(), t.getMonth(), t.getDate())
}

/** The change of the saved line per local hour (*hourly*) or day, from the
 *  line's points (end of each step, ISO; the first is where it starts)
 *  and those of the plan after them.  A bar that reaches into the plan is
 *  a plan bar.  The bars add up to the line's change. */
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
      const end = hourly
        ? new Date(start.getFullYear(), start.getMonth(), start.getDate(), start.getHours() + 1)
        : new Date(start.getFullYear(), start.getMonth(), start.getDate() + 1)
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
