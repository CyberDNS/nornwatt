// The savings timeline as a chart (components/SavingsTimeline): the settled
// saving as a line up to now, its change per day or hour as bars in a lane of
// their own, the money held for later in a lane per kind of controlled
// device, each on its own money scale, and the import price in a quiet strip
// that runs on into the active plan's prices.  Pure: the data, the colours
// and the screen come in as arguments.
import type { SavingsTimelineResponse } from '../../api'
import type { GroupKey } from '../colors'
import type { Bar, Lane, LaneKind } from './index'
import { phrase, t } from '../../i18n'
import { withAlpha } from '../chartTheme'
import { currencySymbol, fmtMoney, fmtPricePerKwh, minorUnit, moneyTickFormat, priceScale, priceValue, roundsToZero } from '../money'
import { dayTickStops, plotTime } from '../plotTime'
import { laneLayout } from '../timeline/build'
import { LANES, laneTitle, measuredWords, nowLabel, heldWords, splitAtZero } from './index'

type Trace = Record<string, unknown>
type Layout = Record<string, unknown>

/** Lane heights (px): the saved line, its change as bars, one per held kind,
 *  then the price; and the row above each lane for its title. */
const SAVED_PX = 200
const BARS_PX = 72
const LANE_PX = 84
const PRICE_PX = 56
export const TITLE_PX = 30
const LEFT_PX = 52
/** Room below the plot for the two lines of the time axis (more than the
 *  frame's own, so the axis never pushes the lanes away from their titles). */
const BOTTOM_PX = 48
/** On a narrow screen the cars' names get a line of their own under the
 *  lane's title, and the lane the room for it. */
const LEGEND_PX = 18

/** The price strip's title. */
export const priceTitle = () => t('savings.timeline.importPrice')

/** The colours the chart draws with (lib/chartTheme series()). */
export interface TimelineColours { saving: string, import: string, neutral: string }
/** The colour of a device (lib/colors Resolver.device). */
export type DeviceColour = (id: string, group: GroupKey) => string

export interface TimelineRow { key: string, title: string, info: string | null, px: number, lane?: Lane, head?: number }

const ms = (iso: string) => new Date(iso).getTime()

/** The whole window (ms): its start to where the plan's prices end. */
export function wholeSpan(d: SavingsTimelineResponse | null): number {
  if (!d) return 0
  const end = d.plan.t.at(-1) ?? d.t.at(-1) ?? d.now
  return ms(end) - ms(d.start)
}

/** The lanes from the top down; row *i* is on y-axis *i* + 1.  *changeLane*:
 *  there are change bars; *narrow*: a phone. */
export function timelineRows(d: SavingsTimelineResponse, changeLane: boolean, hourly: boolean, narrow: boolean): TimelineRow[] {
  return [
    { key: 'saved', title: t('savings.timeline.saved'), info: null, px: SAVED_PX },
    ...(changeLane
      ? [{ key: 'change', title: hourly ? t('savings.timeline.changePerHour') : t('savings.timeline.changePerDay'), info: null, px: BARS_PX }]
      : []),
    // Nothing measured yet: the saved lane's words stand for the whole chart,
    // no lane of held money at zero beneath them.
    ...(d.state === 'not_measured' ? [] : d.lanes).map((lane) => {
      const head = lane.kind === 'car' && narrow ? LEGEND_PX : 0
      return { key: lane.kind, title: laneTitle(lane.kind), info: LANES[lane.kind].info, px: LANE_PX + head, lane, head }
    }),
  ]
}

const yRef = (i: number) => (i === 0 ? 'y' : `y${i + 1}`)
const yKey = (i: number) => (i === 0 ? 'yaxis' : `yaxis${i + 1}`)

/** Where the lanes go: `lanes` each lane's plot area, `tops` where its title
 *  row starts (shares of the plot), above what the lane's head takes. */
export function timelineShape(rows: TimelineRow[]) {
  const s = laneLayout(rows.map(r => r.px), true, true, PRICE_PX, TITLE_PX)
  const plot = s.height - s.margin.t - s.margin.b
  return {
    ...s, height: s.height - s.margin.b + BOTTOM_PX, margin: { ...s.margin, b: BOTTOM_PX },
    tops: s.lanes.map(l => l[1]),
    lanes: s.lanes.map((l, i) => [l[0], l[1] - (rows[i].head ?? 0) / plot] as [number, number]),
  }
}
export type TimelineShape = ReturnType<typeof timelineShape>

/** The group of a lane's kind: its devices without a colour of their own take its colour. */
const KIND_GROUP: Record<LaneKind, GroupKey> = { batteries: 'battery', car: 'car', device: 'heating' }

/** A lane's series with the colour and the name each is drawn with: the
 *  device's own colour, the batteries together their group's. */
export function drawnSeries(lane: Lane, colourOf: DeviceColour) {
  return lane.series.map(s => ({
    s,
    colour: colourOf(s.id, KIND_GROUP[lane.kind]),
    label: lane.series.length > 1 || lane.kind !== 'batteries' ? s.label : t('savings.timeline.batteries'),
  }))
}

/** Which side of the "now" line its labels stand on: the left when the line
 *  is near the right edge, so they stay inside the plot. */
export function nowSide(d: SavingsTimelineResponse): 'left' | 'right' {
  const whole = wholeSpan(d)
  if (!d.t.length || !whole) return 'right'
  return (ms(d.t.at(-1)!) - ms(d.start)) / whole > 0.6 ? 'left' : 'right'
}

export function timelineTraces(
  d: SavingsTimelineResponse, rows: TimelineRow[], bars: Bar[], hourly: boolean,
  c: TimelineColours, colourOf: DeviceColour,
): Trace[] {
  const out: Trace[] = []
  // The label's words are made here, per point, rounded as the page rounds:
  // money to its minor unit, kWh to one decimal, prices as everywhere.
  const hover = (texts: (string | null)[]) =>
    ({ hovertext: texts.map(x => x ?? ''), hovertemplate: '%{hovertext}<extra></extra>' })
  const savedWords = phrase('savings.timeline.savedHover', 'amount')
  const savedHover = (ys: (number | null)[]) => ys.map(v => (v == null ? null : savedWords(fmtMoney(v, true))))
  // Change bars: per day, per hour when the span shown is short, in their own lane.
  if (bars.length) {
    const mine = bars
    const colour = (v: number) => (v >= 0 ? c.saving : c.import)
    const changeWords = phrase(hourly ? 'savings.timeline.changeThisHour' : 'savings.timeline.changeThisDay', 'amount')
    out.push({
      type: 'bar', name: t('savings.timeline.change'), yaxis: yRef(1),
      x: mine.map(b => plotTime(new Date((b.start.getTime() + b.end.getTime()) / 2).toISOString())),
      width: mine.map(b => (b.end.getTime() - b.start.getTime()) * 0.86),
      y: mine.map(b => b.change),
      marker: { color: mine.map(b => withAlpha(colour(b.change), 0.28)) },
      ...hover(mine.map(b => changeWords(fmtMoney(b.change, true)))),
    })
  }
  // Nothing measured yet: no saved line (the lane says so, timelineLayout).
  const wait = savedWait(d) != null
  // The saved line: green above zero, red below; up to now only.
  const split = splitAtZero(d.t.map(ms), wait ? [] : d.saved)
  const sx = split.x.map(v => plotTime(new Date(v).toISOString()))
  for (const [ys, colour] of [[split.above, c.saving], [split.below, c.import]] as const) {
    if (!ys.some(v => v != null && v !== 0)) continue
    out.push({
      type: 'scatter', mode: 'lines', name: t('savings.timeline.saved'), yaxis: 'y', x: sx, y: ys,
      line: { color: colour, width: 2.5 }, connectgaps: false, showlegend: false,
      ...hover(savedHover(ys)),
    })
  }
  // A line at zero for a window without any change keeps the axis.
  // Nothing measured: an invisible point keeps the saved lane (and its words) in place.
  if (wait) {
    out.push({ type: 'scatter', mode: 'lines', name: t('savings.timeline.saved'), yaxis: 'y', x: [plotTime(d.start)], y: [0],
               line: { width: 0 }, showlegend: false, hoverinfo: 'skip' })
  }
  if (!wait && !out.some(x => x.type === 'scatter')) {
    out.push({ type: 'scatter', mode: 'lines', name: t('savings.timeline.saved'), yaxis: 'y', x: d.t.map(plotTime), y: d.t.map(() => 0),
               line: { color: c.neutral, width: 2 }, ...hover(savedHover(d.t.map(() => 0))) })
  }
  // Held for later: one lane per kind, in money.  Its crosshair: per battery
  // group, car or device the money, who paid first, the kWh, a device's
  // own difference and since when.
  // The kind's total as a quiet area behind, a step line per battery
  // group, car or device in front.
  const x = d.t.map(plotTime)
  // Before the profile's first recorded slot nothing is known: a gap, not a zero.
  const first = d.since ? ms(d.since) : null
  const known = (ys: number[]) => ys.map((v, k) => (first != null && ms(d.t[k]) < first ? null : v))
  rows.forEach((row, i) => {
    if (!row.lane) return
    const lane = row.lane
    const yaxis = yRef(i)
    out.push({
      type: 'scatter', mode: 'lines', name: t('savings.timeline.laneTotal', { lane: laneTitle(lane.kind) }), yaxis, x, y: known(lane.open),
      line: { width: 0, shape: 'hv' }, fill: 'tozeroy', fillcolor: withAlpha(c.neutral, 0.16),
      showlegend: false, hoverinfo: 'skip',
    })
    for (const { s, colour, label } of drawnSeries(lane, colourOf)) {
      const words = heldWords(s, label)
      out.push({
        type: 'scatter', mode: 'lines', name: label, yaxis, x, y: known(s.open), connectgaps: false,
        line: { color: colour, width: 1.8, shape: 'hv' }, showlegend: false,
        ...hover(s.open.map((_, k) => (first != null && ms(d.t[k]) < first ? null : words(k)))),
      })
    }
  })
  // The price, quiet, in its unit per kWh (ct/kWh).
  const raw = [...d.price, ...d.plan.price]
  const prices = raw.map(v => (v == null ? null : priceValue(v)))
  const priceWords = phrase('savings.timeline.priceHover', 'price')
  out.push({
    type: 'scatter', mode: 'lines', name: priceTitle(), yaxis: yRef(rows.length),
    x: [...d.t, ...d.plan.t].map(plotTime),
    y: prices,
    line: { color: withAlpha(c.neutral, 0.9), width: 1.2, shape: 'hv' }, showlegend: false,
    ...hover(raw.map(v => (v == null ? null : priceWords(fmtPricePerKwh(v))))),
  })
  return out
}

/** While the range's saved figure has no measured result (none in the range,
 *  or the profile's first day): the words the saved lane shows instead of a
 *  line ("Measuring since 31/12 14:45"); null once it is measured. */
export function savedWait(d: SavingsTimelineResponse): string | null {
  return d.state === 'not_measured' || d.state === 'measuring'
    ? measuredWords(null, d.state, d.since).text : null
}

/** The saved line's range when it hardly moves: at least twenty minor units
 *  around it, so no two ticks read the same ("0.00" twice); undefined (the
 *  chart's own) once it moves more. */
export function savedRange(values: number[]): [number, number] | undefined {
  const lo = Math.min(0, ...values)
  const hi = Math.max(0, ...values)
  const half = 10 * minorUnit()
  if (hi - lo >= 2 * half) return undefined
  const mid = (lo + hi) / 2
  return [mid - half, mid + half]
}

/** A small lane's range: zero and every value, with room above and below. */
export function padded(values: number[]): [number, number] {
  const lo = Math.min(0, ...values)
  const hi = Math.max(0, ...values)
  if (hi - lo === 0) return [-1, 1]
  // Small amounts: a few minor units around them, so the ticks stay distinct
  // ("0.00" twice) and agree with the figure at now.
  const half = 10 * minorUnit()
  if (hi - lo < 2 * half) return [(lo + hi) / 2 - half, (lo + hi) / 2 + half]
  const pad = (hi - lo) * 0.15
  return [lo - pad, hi + pad]
}

export function timelineLayout(
  d: SavingsTimelineResponse, rows: TimelineRow[], s: TimelineShape, bars: Bar[], c: TimelineColours, dark: boolean,
): Layout {
  const axis = (domain: [number, number], extra: Record<string, unknown> = {}) => ({
    domain, zeroline: true, ticks: '', nticks: 3, ...extra,
  })
  const out: Record<string, unknown> = {
    height: s.height,
    margin: { ...s.margin, l: LEFT_PX, r: 18 },
    // As the Home timeline reads: the nearest point, on an opaque label.
    hovermode: 'closest',
    hoverdistance: 40,
    hoverlabel: {
      bgcolor: dark ? '#1f2430' : '#ffffff', bordercolor: dark ? '#4a5266' : '#c3c8d6',
      font: { size: 12, color: dark ? '#e8eaf0' : '#1a1f2b' },
    },
    barmode: 'overlay',
    showlegend: false,
    xaxis: {
      type: 'date', tickangle: 0, showspikes: true, spikemode: 'across', spikesnap: 'cursor',
      spikethickness: 1, spikedash: 'solid', spikecolor: c.neutral,
      tickformatstops: dayTickStops(),
      range: [plotTime(d.start), plotTime(d.plan.t.at(-1) ?? d.t.at(-1) ?? d.now)],
      // The times along the bottom, below the price, not under the first lane.
      anchor: yRef(rows.length),
    },
  }
  rows.forEach((row, i) => {
    const money = row.key === 'saved' ? d.saved
      : row.key === 'change' ? bars.map(b => b.change)
        : [...(row.lane?.open ?? []), ...(row.lane?.series.flatMap(x => x.open) ?? [])]
    // The small lanes keep zero off their edges (its label would stand in
    // the next lane's title row); one with nothing open a scale around zero.
    const flat = row.key === 'saved' ? savedRange(money) : undefined
    out[yKey(i)] = axis(s.lanes[i], {
      // The unit stands once, upright, in the tick labels (an axis title is turned).
      ticksuffix: ` ${currencySymbol()}`, tickformat: moneyTickFormat(money),
      // The saved lane's scale is fixed from its data, so a zoom or pan in time never moves it.
      ...(row.key === 'saved' ? { range: flat ?? padded(money) } : { nticks: 2, range: padded(money) }),
      // A lane that stays at zero has no scale: its "now" label says the amount.
      ...(row.lane && money.every(v => roundsToZero(v)) ? { showticklabels: false } : {}),
    })
  })
  // Nothing measured yet: the saved lane carries the words, no scale.
  const wait = savedWait(d)
  const savedAt = rows.findIndex(r => r.key === 'saved')
  if (wait && savedAt >= 0) {
    out[yKey(savedAt)] = axis(s.lanes[savedAt], { range: [-1, 1], showticklabels: false, zeroline: false, showgrid: false })
  }
  out[yKey(rows.length)] = axis(s.price!, { ticksuffix: ` ${priceScale().unit}`, zeroline: false, nticks: 2 })
  // Now: a line through every lane, and each lane's value there, inside the
  // plot on the side of the line that has room.
  const annotations: Record<string, unknown>[] = []
  if (wait && savedAt >= 0) {
    annotations.push({ x: 0.5, y: 0.5, xref: 'paper', yref: `${yRef(savedAt)} domain`, text: wait,
                       showarrow: false, font: { color: c.neutral, size: 13 } })
  }
  const nowX = d.t.length ? plotTime(d.t.at(-1)!) : null
  const whole = wholeSpan(d)
  if (nowX) {
    out.shapes = [{ type: 'line', xref: 'x', yref: 'paper', x0: nowX, x1: nowX, y0: 0, y1: 1,
                    line: { color: c.neutral, width: 1, dash: 'dash' } }]
    const left = nowSide(d) === 'left'
    const at = (onLeft: boolean) => ({ showarrow: false, xanchor: onLeft ? 'right' : 'left', xshift: onLeft ? -4 : 4 })
    const side = at(left)
    const last = d.saved.at(-1) ?? 0
    // The saved figure stands clear of its own line: above a rising line on
    // its left, above a falling one on its right (below zero the other way).
    const rising = last >= (d.saved.at(-9) ?? d.saved[0] ?? 0)
    const frac = whole ? (ms(d.t.at(-1)!) - ms(d.start)) / whole : 1
    const savedLeft = frac < 0.25 ? false : frac > 0.8 ? true : (last >= 0) === rising
    if (!wait) {
      annotations.push({ x: nowX, y: last, xref: 'x', yref: 'y', text: `<b>${fmtMoney(last, true)}</b>`,
                         ...at(savedLeft), yanchor: last >= 0 ? 'bottom' : 'top', yshift: last >= 0 ? 6 : -6,
                         font: { color: last < 0 ? c.import : c.saving, size: 12 } })
    }
    rows.forEach((row, i) => {
      if (!row.lane) return
      annotations.push({ x: nowX, y: 1, xref: 'x', yref: `${yRef(i)} domain`,
                         text: `<b>${nowLabel(row.lane)}</b>`,
                         ...side, yanchor: 'top', font: { size: 11 } })
    })
  }
  out.annotations = annotations
  return out
}
