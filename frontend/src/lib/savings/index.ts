// The words and shapes of the saved figure (server: core/savings.saved_series,
// /api/savings `figures`, /api/savings/timeline): how a figure reads, the
// sentence above the timeline, the cause of a loss, what each held-for-later
// lane means, and the change bars of the timeline.
import { fmtEur, fmtKwh } from '../format'

/** Within this much of zero (€) a figure reads "about even". */
export const EVEN_EUR = 0.10

export type Tone = 'gain' | 'loss' | 'even'

/** A saved figure in words: "+3.20 €", "−1.10 €" or "about even". */
export function savedWords(v: number | null | undefined): { text: string, tone: Tone | null } {
  if (v == null) return { text: '—', tone: null }
  if (Math.abs(v) <= EVEN_EUR) return { text: 'about even', tone: 'even' }
  return { text: fmtEur(v, true), tone: v > 0 ? 'gain' : 'loss' }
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

/** All the energy held for later now (kWh), over every kind. */
export function heldTotal(fig: Pick<Figure, 'held_kwh'> | null | undefined): number | null {
  const values = Object.values(fig?.held_kwh ?? {})
  return values.length ? values.reduce((a, v) => a + v, 0) : null
}

function overDays(days: number): string {
  return days === 1 ? 'today' : `over the last ${days} days`
}

/** "Ahead by 3.20 € over the last 7 days; 4.1 kWh held for later." */
export function sentence(fig: Figure | null | undefined): string | null {
  if (!fig) return null
  const over = overDays(fig.days)
  const head = Math.abs(fig.saved) <= EVEN_EUR
    ? `About even ${over}`
    : `${fig.saved > 0 ? 'Ahead' : 'Behind'} by ${fmtEur(Math.abs(fig.saved))} ${over}`
  const held = heldTotal(fig)
  return held == null ? `${head}.` : `${head}; ${fmtKwh(held)} held for later.`
}

/** What a loss came from: the group with the largest negative share of the
 *  window, below −0.10 €; null otherwise. *labels*: group id → name. */
export function causeLine(fig: Figure | null | undefined, labels: Record<string, string>): string | null {
  if (!fig || fig.saved >= -EVEN_EUR) return null
  let worst: [string, number] | null = null
  for (const [id, v] of Object.entries(fig.by_group ?? {}))
    if (v < -EVEN_EUR / 2 && (!worst || v < worst[1])) worst = [id, v]
  if (!worst) return null
  const name = worst[0] === 'power_charges' ? 'Power charges' : labels[worst[0]] ?? worst[0]
  return `Mostly from ${name}: ${fmtEur(worst[1], true)}.`
}

// ── The held-for-later lanes ────────────────────────────────────────────────

export type LaneKind = 'batteries' | 'car' | 'device'

interface LaneText { title: string, info: string }

/** The lanes: all "Held for later", each says in plain words what it holds
 *  and why it is counted in kWh. */
export const LANES: Record<LaneKind, LaneText> = {
  batteries: {
    title: 'Held for later: batteries',
    info: 'Energy in the batteries beyond what they would hold without Nornwatt. It is already paid for; '
      + 'without Nornwatt the house would still have to buy it. Below zero: the batteries hold less.',
  },
  car: {
    title: 'Held for later: cars',
    info: 'Energy charged into each car before it would have been charged without Nornwatt. It is already '
      + 'paid for; without Nornwatt the car would still have to charge it. Below zero: the car is behind.',
  },
  device: {
    title: 'Held for later: heating & cooling',
    info: 'A heating or cooling device does not store kWh, but it can run ahead of the same device on its own '
      + 'thermostat: a room 0.8 °C warmer, a tank 3 °C hotter, an aquarium cooled 0.5 °C further. That head '
      + 'start was bought now, so the device runs less later. The kWh are what the device on its own would '
      + 'still have to use to get there; next to them stands the difference in the device\'s own unit. '
      + 'Below zero: the device is behind and has to catch up.',
  },
}

/** A lane's name: "Held for later: batteries". */
export function laneTitle(kind: LaneKind): string {
  return LANES[kind].title
}

/** What the page's explanation says about holding energy for later. */
export const HELD_EXPLANATION = 'Saved is what was booked plus what the active plan expects from the energy '
  + 'the house holds right now beyond the house without Nornwatt: bought already, while the house without '
  + 'Nornwatt still has to buy it. The lanes below show it per kind of device, in kWh so they can be compared. '
  + Object.values(LANES).map(l => `${l.title.replace('Held for later: ', '').replace(/^./, c => c.toUpperCase())}: ${l.info}`).join(' ')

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

function signed(v: number, digits: number): string {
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
