// The frame of a timeline: turns lanes (a device with its series, or the
// Combined lane of a group) and the data into Plotly traces and a layout.
// The lanes are stacked on one time axis, each with its power axis and,
// where it has one, a % or °C axis on the right; the price is a strip below
// them, once.  A device's own page is the case of one lane.
import type { Axis, Lane, SeriesContext, SeriesDescriptor, TimelineData, Trace } from './types'
import { withAlpha } from '../chartTheme'
import { shownUnit, toShownIn } from '../format'
import { priceScale } from '../money'
import { dayTickStops, narrowTickStops, plotFormat, plotTime } from '../plotTime'
import { expectedAsPlan, powerColor, seg } from './series'
import { cycleMarks } from '../cycle'
import { t } from '../../i18n'

/** Heights (px): a lane (taller when it is the only one), the price strip,
 *  the room for a lane's title above it and the gap above the strip. */
export const LANE_PX = { single: 220, many: 150 }
export const STRIP_PX = 76
const TITLE_PX = 26
const STRIP_GAP_PX = 18
const MARGIN = { t: 16, titled: 34, b: 34 }

/** Where the lanes and the price strip go: each lane's y-domain from the
 *  top down, the strip's at the bottom (shares of the plot height), and the
 *  height of the chart.  *lanes*: how many, or the height of each (px);
 *  *stripPx*: the strip's height where it is not the standard one;
 *  *titlePx*: room for a title row above every lane and above the strip
 *  (for a chart whose strip has a title too). */
export function laneLayout(
  lanes: number | number[], withPrice: boolean, titled: boolean, stripPx = STRIP_PX, titlePx?: number,
) {
  const n = typeof lanes === 'number' ? lanes : lanes.length
  const heights = typeof lanes === 'number' ? Array.from({ length: n }, () => (n === 1 ? LANE_PX.single : LANE_PX.many)) : lanes
  const gap = titlePx ?? (titled ? TITLE_PX : 14)
  const strip = withPrice ? stripPx + (titlePx ?? STRIP_GAP_PX) : 0
  const plot = heights.reduce((a, h) => a + h, 0) + (n - 1) * gap + strip
  const top = titlePx ?? (titled ? MARGIN.titled : MARGIN.t)
  const r = (v: number) => Math.round(v * 10_000) / 10_000
  const domains: [number, number][] = []
  let y = plot
  for (const lane of heights) {
    domains.push([r((y - lane) / plot), r(y / plot)])
    y -= lane + gap
  }
  return {
    lanes: domains,
    price: withPrice ? [0, r(stripPx / plot)] as [number, number] : null,
    height: top + MARGIN.b + plot,
    margin: { t: top, b: MARGIN.b },
  }
}

/** The price strip of a one-lane chart (share of the height). */
export const PRICE_DOMAIN = laneLayout(1, true, false).price!

/** The axis ids of lane *i* (0 = the top one): power, then the % or °C axis. */
const axisIds = (i: number) => ({ kw: 2 * i + 1, second: 2 * i + 2 })
const ref = (n: number) => (n === 1 ? 'y' : `y${n}`)
const key = (n: number) => (n === 1 ? 'yaxis' : `yaxis${n}`)

/** Whether a series is shown in a lane: it has data and is on. */
export function isShown(d: SeriesDescriptor, data: TimelineData, on: Record<string, boolean>): boolean {
  return d.available(data) && (d.always || (on[d.key] ?? d.defaultOn(data)))
}

/** The price strip: its price and the layers drawn under it (its range). */
export interface Price { data: TimelineData, descriptor: SeriesDescriptor, under?: SeriesDescriptor[] }

export interface Chip { key: string, label: string, on: boolean }

/** The layers that have data in some lane (or the price), each with whether
 *  it is shown.  One chip acts on every lane that has the layer. */
export function laneChips(lanes: Lane[], price: Price | null, on: Record<string, boolean>): Chip[] {
  const out = new Map<string, Chip>()
  const add = (d: SeriesDescriptor, data: TimelineData) => {
    if (d.always || !d.available(data) || out.has(d.key)) return
    out.set(d.key, { key: d.key, label: d.label, on: on[d.key] ?? d.defaultOn(data) })
  }
  for (const lane of lanes) for (const d of lane.descriptors) add(d, lane.data)
  if (price) {
    add(price.descriptor, price.data)
    for (const d of price.under ?? []) add(d, price.data)
  }
  return [...out.values()]
}

/** The series that have data, each with whether it is shown (chips), on a one-lane chart. */
export function chips(data: TimelineData, descriptors: SeriesDescriptor[], on: Record<string, boolean>): Chip[] {
  return laneChips(...single(data, descriptors, { category: null, colors: {} }), on)
}

/** What the chips start with, before the user picks. */
export function defaultChips(data: TimelineData, descriptors: SeriesDescriptor[]): Record<string, boolean> {
  return Object.fromEntries(descriptors.filter(d => !d.always).map(d => [d.key, d.defaultOn(data)]))
}

// Ticks per view: hours with the weekday; days (hours when zoomed in) as
// many as the width takes; months.  A narrow chart has no room for a date at
// every tick: the time alone and the day once where it starts, in every view.
const ticks = (narrow: boolean): Record<TimelineData['view'], Record<string, unknown>> => (narrow
  ? {
      short: { tickangle: 0, tickformatstops: narrowTickStops() },
      mid: { tickangle: 0, tickformatstops: narrowTickStops() },
      long: { tickangle: 0, tickformatstops: narrowTickStops() },
    }
  : {
      short: { tickangle: 0, tickformat: plotFormat('timeOverDay') },
      mid: { tickangle: 0, tickformatstops: dayTickStops() },
      long: { dtick: 'M1', tick0: '2000-01-01', tickformat: plotFormat('monthOverYear'), tickangle: 0 },
    })

/** The longest tariff label a narrow chart shows in full; a longer one is
 *  cut, its whole text on hover. */
const NARROW_LABEL = 48

// The width of a phone chart's plot area (px) without and with a second axis
// (the chart's margins: 50 left, 12 or 50 right), kept a little below what a
// small phone really has; the average width of a title character at 11 px, of
// the word "now" at 10 px, and the gap kept between them.  Plotly cannot
// measure text before it is drawn; the estimate errs towards leaving the word out.
const NARROW_PLOT_PX = 240
const NARROW_PLOT_SECOND_PX = 200
const TITLE_CHAR_PX = 6.2
const NOW_WORD_PX = 22
const NOW_GAP_PX = 6

/** On a narrow chart: whether the word "now" (centred on the line for now)
 *  would lie over the first lane's title, which starts at the left edge in
 *  the same row.  Then the word is left out: the line, "measured" and "plan"
 *  say where now is. */
function nowHitsTitle(first: Lane, data: TimelineData, secondAxis: boolean): boolean {
  if (!first.title) return false
  const from = Date.parse(data.start)
  const span = Date.parse(data.end) - from
  if (!(span > 0)) return false
  const nowPx = ((Date.parse(data.now) - from) / span) * (secondAxis ? NARROW_PLOT_SECOND_PX : NARROW_PLOT_PX)
  const titlePx = (first.title.length + (first.to ? 2 : 0)) * TITLE_CHAR_PX
  return nowPx - NOW_WORD_PX / 2 - NOW_GAP_PX < titlePx
}

/** The energy of a lane in the range shown (kWh), to pick the lanes that
 *  matter most when there are many. */
export function laneEnergy(d: TimelineData): number {
  let kwh = 0
  for (const s of d.segments) {
    for (const r of s.rows) {
      if (d.view === 'long') { kwh += Math.abs(r.in_kwh ?? 0) + Math.abs(r.out_kwh ?? 0); continue }
      const h = r.hours ?? (s.step_minutes ?? 60) / 60
      kwh += Math.abs(r.kw ?? (s.kind === 'past' ? 0 : r.forecast_kw ?? 0)) * h
    }
  }
  return kwh
}

/** At most this many device lanes are open before "Show all". */
export const MAX_LANES = 6

/** The device lanes to show: all of them, or the *max* with the most energy
 *  in the range shown, in their own order. */
export function visibleLanes<T extends { data: TimelineData }>(lanes: T[], all: boolean, max = MAX_LANES): T[] {
  if (all || lanes.length <= max) return lanes
  const top = new Set([...lanes].sort((a, b) => laneEnergy(b.data) - laneEnergy(a.data)).slice(0, max))
  return lanes.filter(l => top.has(l))
}

function single(data: TimelineData, descriptors: SeriesDescriptor[], ctx: SeriesContext): [Lane[], Price | null] {
  const price = descriptors.find(d => d.axis === 'price')
  const lane: Lane = { key: data.device_id ?? 'device', title: null, data, ctx,
    descriptors: descriptors.filter(d => d.axis !== 'price') }
  return [[lane], price ? { data, descriptor: price } : null]
}

/** One device on a chart of its own. */
export function buildTimeline(
  data: TimelineData,
  descriptors: SeriesDescriptor[],
  on: Record<string, boolean>,
  ctx: SeriesContext,
) {
  const [lanes, price] = single(data, descriptors, ctx)
  return buildLanes(lanes, price, on, ctx.colors)
}

/** Lanes stacked on one time axis and the price strip below them.  The
 *  parts of time (measured, now, plan, outlook) come from the first lane. */
export function buildLanes(
  lanes: Lane[],
  price: Price | null,
  on: Record<string, boolean>,
  colors: Record<string, string>,
  opts: { stripPx?: number, narrow?: boolean } = {},
): { traces: Trace[], layout: Record<string, unknown>, shown: SeriesDescriptor[], height: number } {
  const data = lanes[0].data
  const long = data.view === 'long'
  const hasPrice = price != null && isShown(price.descriptor, price.data, on)
  const titled = lanes.some(l => l.title)
  const sized = lanes.some(l => l.px)
  const frame = laneLayout(sized ? lanes.map(l => l.px ?? LANE_PX.many) : lanes.length, hasPrice, titled, opts.stripPx)
  const priceAxis = 2 * lanes.length + 1

  const traces: Trace[] = []
  const shown: SeriesDescriptor[] = []
  const shapes: Record<string, unknown>[] = []
  const annotations: Record<string, unknown>[] = []
  const layout: Record<string, unknown> = {}

  lanes.forEach((lane, i) => {
    const ids = axisIds(i)
    const mine = lane.descriptors.filter(d => isShown(d, lane.data, on))
    const axisOf: Record<Axis, number> = { kw: ids.kw, pct: ids.second, value: ids.second, price: priceAxis }
    for (const d of mine) {
      if (!shown.some(s => s.key === d.key)) shown.push(d)
      for (const t of d.build(lane.data, lane.ctx)) traces.push({ ...t, yaxis: ref(axisOf[d.axis]) })
    }
    const second = mine.find(d => d.axis === 'pct' || d.axis === 'value')
    const domain = frame.lanes[i]
    layout[key(ids.kw)] = {
      title: long ? 'kWh' : 'kW', zeroline: true, domain, anchor: 'x', nticks: lanes.length > 1 ? 4 : undefined,
    }
    if (second) {
      layout[key(ids.second)] = second.axis === 'pct'
        ? { title: '%', overlaying: ref(ids.kw), side: 'right', showgrid: false, range: [0, 105], tickvals: [0, 50, 100], anchor: 'x' }
        : { title: shownUnit(lane.data.band?.unit) || t('timeline.axis.value'), overlaying: ref(ids.kw), side: 'right', showgrid: false, nticks: 4, anchor: 'x' }
      // The band a value is kept in.
      if (second.axis === 'value' && lane.data.band) {
        for (const y of [lane.data.band.bottom, lane.data.band.top]) {
          if (y == null) continue
          const at = toShownIn(lane.data.band.unit, y)
          shapes.push({ type: 'line', xref: 'paper', x0: 0, x1: 1, yref: ref(ids.second), y0: at, y1: at,
            line: { color: colors.soc, width: 1, dash: 'dot' } })
        }
      }
    }
    if (lane.title) {
      const text = lane.to ? `<a href="#${lane.to}" target="_self">${lane.title} ›</a>` : lane.title
      annotations.push({ x: 0, xref: 'paper', xanchor: 'left', y: domain[1], yref: 'paper', yanchor: 'bottom',
        yshift: 2, text, showarrow: false, captureevents: !!lane.to, font: { size: 11, color: colors.neutral } })
    }
  })

  if (hasPrice) {
    const ctx = { category: null, colors }
    for (const d of (price!.under ?? []).filter(u => isShown(u, price!.data, on))) {
      for (const t of d.build(price!.data, ctx)) traces.push({ ...t, yaxis: ref(priceAxis) })
      shown.push(d)
    }
    for (const t of price!.descriptor.build(price!.data, ctx)) {
      traces.push({ ...t, yaxis: ref(priceAxis) })
    }
    shown.push(price!.descriptor)
    layout[key(priceAxis)] = { title: priceScale().perKwh, domain: frame.price, anchor: 'x', nticks: 3, zeroline: false }
    // Which tariff's price (a heat pump on its own tariff shows its own),
    // above the strip: inside it, it would lie on the price line.
    if (price!.data.tariff.label) {
      const full = t('timeline.priceOf', { tariff: price!.data.tariff.label })
      const cut = opts.narrow && full.length > NARROW_LABEL
      annotations.push({ x: 0, xref: 'paper', xanchor: 'left', y: frame.price![1], yref: 'paper', yanchor: 'bottom',
        yshift: 1, text: cut ? `${full.slice(0, NARROW_LABEL - 1).trimEnd()}…` : full, hovertext: cut ? full : undefined,
        showarrow: false, font: { size: 10, color: colors.neutral } })
    }
  }

  if (!long) {
    // The parts of time, named on the chart: measured | now | plan | outlook,
    // the future lightly shaded (the outlook a little more).
    const now = plotTime(data.now)
    const end = plotTime(data.end)
    const outlook = seg(data, 'outlook')
    const outlookFrom = outlook ? plotTime(outlook.start) : null
    const planTo = data.plan_end ? plotTime(data.plan_end) : end
    const shade = (x0: string, x1: string, alpha: number) => shapes.push({
      type: 'rect', xref: 'x', yref: 'paper', x0, x1, y0: 0, y1: 1, layer: 'below', line: { width: 0 },
      fillcolor: withAlpha(colors.neutral, alpha) })
    const label = (x: string, text: string, xanchor: 'left' | 'right') => annotations.push({
      x, xref: 'x', y: 1, yref: 'paper', yanchor: 'top', xanchor, xshift: xanchor === 'left' ? 4 : -4,
      text, showarrow: false, font: { size: 10, color: colors.neutral } })
    if (planTo > now) shade(now, planTo, 0.07)
    if (outlookFrom && outlook && plotTime(outlook.end) > outlookFrom) shade(outlookFrom, plotTime(outlook.end), 0.14)
    shapes.push({ type: 'line', xref: 'x', yref: 'paper', x0: now, x1: now, y0: 0, y1: 1,
      line: { color: colors.neutral, width: 1.5 } })
    const secondAxis = Object.keys(layout).some(k => (layout[k] as { overlaying?: string }).overlaying)
    if (!(opts.narrow && nowHitsTitle(lanes[0], data, secondAxis))) {
      annotations.push({ x: now, xref: 'x', y: 1, yref: 'paper', yanchor: 'bottom', text: t('timeline.part.now'), showarrow: false,
        font: { size: 10, color: colors.neutral } })
    }
    if (plotTime(data.start) < now) label(now, t('timeline.part.measured'), 'right')
    // A device with neither a plan nor a forecast (only measured) has the time ahead, not a plan.
    const planned = expectedAsPlan(data)
      || (seg(data, 'plan')?.rows ?? []).some(r => r.kw != null || r.pv_forecast_kw != null || r.solar_kw != null)
    if (planTo > now) label(now, planned ? t('timeline.part.plan') : t('timeline.part.ahead'), 'left')
    if (outlookFrom && outlook && plotTime(outlook.end) > outlookFrom) label(outlookFrom, t('timeline.part.outlook'), 'left')
  }

  if (!long) {
    // A car that is not plugged in: a dashed line at its expected arrival,
    // in its own lane (the house: over the whole chart, named).
    const mark = (from: string, y0: number, y1: number, text: string, color = colors.car) => {
      const x = plotTime(from)
      if (x < plotTime(data.start) || x > plotTime(data.end)) return
      shapes.push({ type: 'line', xref: 'x', yref: 'paper', x0: x, x1: x, y0, y1,
        line: { color, width: 1.2, dash: 'dash' } })
      annotations.push({ x, xref: 'x', y: y1, yref: 'paper', yanchor: 'top', xanchor: 'left', xshift: 3,
        text, showarrow: false, font: { size: 10, color } })
    }
    lanes.forEach((lane, i) => {
      const from = lane.data.expected?.from
      if (from) mark(from, frame.lanes[i][0], frame.lanes[i][1], t('timeline.expected'), lane.ctx.color ?? colors.car)
    })
    for (const car of data.expected_cars ?? []) {
      if (car.expected?.from) mark(car.expected.from, 0, 1, t('timeline.carExpected', { car: car.label }))
    }
    // A device whose forecast follows its on/off cycle: the slots the cycle
    // corrects and when the current run or pause likely ends, in its lane.
    lanes.forEach((lane, i) => {
      const c = lane.data.cycle
      if (!c) return
      const marks = cycleMarks(c, lane.data.now, frame.lanes[i][0], frame.lanes[i][1], powerColor(lane.ctx))
      shapes.push(...marks.shapes)
      annotations.push(...marks.annotations)
    })
  }

  const bottom = hasPrice ? priceAxis : axisIds(lanes.length - 1).kw
  const anySecond = Object.keys(layout).some(k => (layout[k] as { overlaying?: string }).overlaying)
  Object.assign(layout, {
    xaxis: {
      type: 'date', range: [plotTime(data.start), plotTime(data.end)], anchor: ref(bottom), ...ticks(!!opts.narrow)[data.view],
    },
    // Several devices stacked in one lane: charging up, giving back down.
    barmode: lanes.some(l => l.ctx.parts?.length || l.ctx.stack) ? 'relative' : 'overlay',
    bargap: long ? 0.15 : 0.08,
    // Explicit: the chart's box changes height with the strip in the same update.
    height: frame.height,
    showlegend: false,
    hovermode: 'closest',
    margin: { t: frame.margin.t, r: anySecond ? 50 : 12, b: frame.margin.b, l: 50 },
    shapes,
    annotations,
  })
  return { traces, layout, shown, height: frame.height }
}
