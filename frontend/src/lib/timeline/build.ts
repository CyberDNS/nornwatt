// The frame of a device's timeline: turns its series (descriptors) and the
// data into Plotly traces and a layout.  Two plot areas share the time axis:
// power (and state of charge or temperature on the right) on top, the price
// in a strip below.
import type { Axis, SeriesContext, SeriesDescriptor, TimelineData, Trace } from './types'
import { withAlpha } from '../chartTheme'
import { plotTime } from '../plotTime'

const Y: Record<Axis, string> = { kw: 'y', pct: 'y2', value: 'y2', price: 'y3' }

/** Price strip below the main area (share of the height). */
export const PRICE_DOMAIN: [number, number] = [0, 0.22]
const MAIN_WITH_PRICE: [number, number] = [0.36, 1]

/** The series that have data, each with whether it is shown (chips). */
export function chips(data: TimelineData, descriptors: SeriesDescriptor[], on: Record<string, boolean>) {
  return descriptors
    .filter(d => !d.always && d.available(data))
    .map(d => ({ key: d.key, label: d.label, on: on[d.key] ?? d.defaultOn(data) }))
}

/** What the chips start with, before the user picks. */
export function defaultChips(data: TimelineData, descriptors: SeriesDescriptor[]): Record<string, boolean> {
  return Object.fromEntries(descriptors.filter(d => !d.always).map(d => [d.key, d.defaultOn(data)]))
}

// Ticks per view: hours with the date under each midnight (Plotly's own
// labels); days (hours when zoomed in) as many as the width takes; months.
const DAY_MS = 86_400_000
const TICKS: Record<TimelineData['view'], Record<string, unknown>> = {
  short: { tickangle: 0, tickformat: '%H:%M<br>%a' },
  mid: { tickangle: 0, tickformatstops: [
    { dtickrange: [null, DAY_MS], value: '%H:%M<br>%a %d.%m.' },
    { dtickrange: [DAY_MS, null], value: '%a<br>%d.%m.' },
  ] },
  long: { dtick: 'M1', tick0: '2000-01-01', tickformat: '%b<br>%Y', tickangle: 0 },
}

/** Height of the chart (px): taller with the price strip. */
export function chartHeight(withPrice: boolean): number {
  return withPrice ? 380 : 290
}

/** Where the outlook begins (plot time), if the data has one. */
function outlookStart(data: TimelineData): string | null {
  const first = [data.outlook[0]?.t, data.price.outlook[0]?.t, data.pv_forecast?.outlook[0]?.t]
    .filter((t): t is string => t != null)
    .sort((a, b) => new Date(a).getTime() - new Date(b).getTime())[0]
  return first ? plotTime(first) : null
}

export function buildTimeline(
  data: TimelineData,
  descriptors: SeriesDescriptor[],
  on: Record<string, boolean>,
  ctx: SeriesContext,
): { traces: Trace[], layout: Record<string, unknown>, shown: SeriesDescriptor[] } {
  const shown = descriptors.filter(d => d.available(data) && (d.always || (on[d.key] ?? d.defaultOn(data))))
  const traces: Trace[] = []
  for (const d of shown) {
    for (const t of d.build(data, ctx)) traces.push({ ...t, yaxis: Y[d.axis] })
  }
  const axes = new Set(shown.map(d => d.axis))
  const hasPrice = axes.has('price')
  const second = shown.find(d => d.axis === 'pct' || d.axis === 'value')
  const long = data.view === 'long'

  const shapes: Record<string, unknown>[] = []
  const annotations: Record<string, unknown>[] = []
  if (!long) {
    // The parts of time, named on the chart: measured | now | plan | outlook,
    // the future lightly shaded (the outlook a little more).
    const now = plotTime(data.now)
    const end = plotTime(data.end)
    const outlookFrom = outlookStart(data)
    const planTo = outlookFrom ?? end
    const shade = (x0: string, x1: string, alpha: number) => shapes.push({
      type: 'rect', xref: 'x', yref: 'paper', x0, x1, y0: 0, y1: 1, layer: 'below', line: { width: 0 },
      fillcolor: withAlpha(ctx.colors.neutral, alpha) })
    const label = (x: string, text: string, xanchor: 'left' | 'right') => annotations.push({
      x, xref: 'x', y: 1, yref: 'paper', yanchor: 'top', xanchor, xshift: xanchor === 'left' ? 4 : -4,
      text, showarrow: false, font: { size: 10, color: ctx.colors.neutral } })
    if (planTo > now) shade(now, planTo, 0.07)
    if (outlookFrom && end > outlookFrom) shade(outlookFrom, end, 0.14)
    shapes.push({ type: 'line', xref: 'x', yref: 'paper', x0: now, x1: now, y0: 0, y1: 1,
      line: { color: ctx.colors.neutral, width: 1.5 } })
    annotations.push({ x: now, xref: 'x', y: 1, yref: 'paper', yanchor: 'bottom', text: 'now', showarrow: false,
      font: { size: 10, color: ctx.colors.neutral } })
    if (plotTime(data.start) < now) label(now, 'measured', 'right')
    // A device without a plan (only measured) has the time ahead, not a plan.
    const planned = data.plan.length > 0 || (data.pv_forecast?.plan.length ?? 0) > 0
    if (planTo > now) label(now, planned ? 'plan' : 'ahead', 'left')
    if (outlookFrom && end > outlookFrom) label(outlookFrom, 'outlook', 'left')
  }
  // The band a value is kept in.
  if (second?.axis === 'value' && data.value) {
    for (const y of [data.value.bottom, data.value.top]) {
      if (y == null) continue
      shapes.push({ type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y2', y0: y, y1: y,
        line: { color: ctx.colors.home, width: 1, dash: 'dot' } })
    }
  }

  const layout: Record<string, unknown> = {
    xaxis: {
      type: 'date', range: [plotTime(data.start), plotTime(data.end)], ...TICKS[data.view],
    },
    yaxis: {
      title: long ? 'kWh' : 'kW', zeroline: true, domain: hasPrice ? MAIN_WITH_PRICE : [0, 1],
    },
    barmode: 'overlay',
    bargap: long ? 0.15 : 0.08,
    // Explicit: the chart's box changes height with the strip in the same update.
    height: chartHeight(hasPrice),
    showlegend: false,
    hovermode: 'closest',
    margin: { t: 16, r: second ? 50 : 12, b: 30, l: 50 },
    shapes,
    annotations,
  }
  if (second) {
    layout.yaxis2 = second.axis === 'pct'
      ? { title: '%', overlaying: 'y', side: 'right', showgrid: false, range: [0, 105], tickvals: [0, 50, 100] }
      : { title: data.value?.unit || 'value', overlaying: 'y', side: 'right', showgrid: false, nticks: 4 }
  }
  if (hasPrice) {
    layout.yaxis3 = { title: 'ct/kWh', domain: PRICE_DOMAIN, anchor: 'x', nticks: 3, zeroline: false }
    // Which tariff's price (a heat pump on its own tariff shows its own).
    if (data.price.tariff_label) {
      annotations.push({ x: 0, xref: 'paper', xanchor: 'left', xshift: 4, y: PRICE_DOMAIN[1], yref: 'paper', yanchor: 'top',
        text: `Price · ${data.price.tariff_label}`, showarrow: false, font: { size: 10, color: ctx.colors.neutral } })
    }
  }
  return { traces, layout, shown }
}
