// Looks, colours and the points of a segment: what every series is drawn from.
import type { Column, Look, PriceSource, Row, Segment, SegmentKind, SeriesContext, TimelineData, Trace } from '../types'
import { withAlpha } from '../../chartTheme'
import { cycleSlotText } from '../../cycle'
import { wrapLines } from '../../format'
import { plotFormat, plotTime } from '../../plotTime'

const MIN = 60_000
export const HOUR = 60 * MIN

/** How strong a look's colour is. */
export const TINT: Record<Look, number> = { measured: 1, intended: 1, plan: 0.5, outlook: 0.25 }

/** The look of each price source. */
export const PRICE_LOOK: Record<PriceSource, Look> = { actual: 'measured', day_ahead: 'plan', estimated: 'outlook' }

/** The colour of a device's power, by what it is. */
export function powerColor(ctx: SeriesContext): string {
  if (ctx.color) return ctx.color
  switch (ctx.category) {
    case 'pv': return ctx.colors.solar
    case 'charger': case 'vehicle': return ctx.colors.car
    case 'thermal_load': return ctx.colors.heating
    case 'meter': case 'sensor': return ctx.colors.gridImport
    case 'battery': return ctx.colors.battery
    default: return ctx.colors.appliance ?? ctx.colors.home
  }
}

/** Production counts down in the data (load convention); a PV system's
 *  timeline shows what it produced, upwards. */
export const sign = (ctx: SeriesContext) => (ctx.category === 'pv' ? -1 : 1)

/** A solid line in the tint of *look*. */
export function lineStyle(look: Look, color: string, width = 1.8): Trace {
  return { line: { color: withAlpha(color, TINT[look]), width, shape: 'hv' } }
}

/** Bars in the tint of *look*. */
export function barStyle(look: Look, color: string): Trace {
  return { type: 'bar', marker: { color: withAlpha(color, TINT[look] * 0.85), line: { width: 0 } } }
}

/** Steps as a line: each value holds until the next, the last one for its own step. */
export function steps(points: { t: string, ms: number, y: number | null }[]): { x: string[], y: (number | null)[] } {
  const x = points.map(p => plotTime(p.t))
  const y = points.map(p => p.y)
  const last = points.at(-1)
  if (last) {
    x.push(plotTime(new Date(new Date(last.t).getTime() + last.ms).toISOString()))
    y.push(last.y)
  }
  return { x, y }
}

/** Bars, each as wide as its step (*ms*), centred on it. */
export function stepBars(points: { t: string, ms: number, y: number | null }[]): Trace {
  return {
    x: points.map(p => plotTime(new Date(new Date(p.t).getTime() + p.ms / 2).toISOString())),
    width: points.map(p => p.ms * 0.88),   // a small gap between steps
    y: points.map(p => p.y),
  }
}

/** The segment of *kind*, if the data has one. */
export function seg(d: TimelineData, kind: SegmentKind): Segment | undefined {
  return d.segments.find(s => s.kind === kind)
}
export const rowsOf = (d: TimelineData, kind: SegmentKind): Row[] => seg(d, kind)?.rows ?? []
/** How long a row's step is: its own (outlook) or its segment's. */
export const rowMs = (s: Segment, r: Row) => (r.hours != null ? r.hours * HOUR : (s.step_minutes ?? 60) * MIN)
export const has = (d: TimelineData, col: Column) => d.columns.includes(col)
/** The rows of *kind* with a value in *col*, each with its step. */
export function points(d: TimelineData, kind: SegmentKind, col: Column, f = 1): { t: string, ms: number, y: number }[] {
  const s = seg(d, kind)
  if (!s) return []
  return s.rows.filter(r => r[col] != null).map(r => ({ t: r.t, ms: rowMs(s, r), y: f * (r[col] as number) }))
}
/** A device the plan does not control: its plan segment has no planned power
 *  of its own, but a forecast.  Ahead, that forecast is what the plan counts
 *  on, so it is drawn as the plan (and the layer "Expected consumption" is
 *  not offered for it). */
export function expectedAsPlan(d: TimelineData): boolean {
  if (!has(d, 'forecast_kw') || rowsOf(d, 'plan').some(r => r.kw != null)) return false
  return [...rowsOf(d, 'plan'), ...rowsOf(d, 'outlook')].some(r => r.forecast_kw != null)
}
/** The crosshair text of each row the on/off cycle corrects ('' for the others). */
export function cycleTexts(d: TimelineData, rows: Row[]): string[] {
  const c = d.cycle
  return rows.map(r => (c && r.cycle_hold != null && r.cycle_on != null
    ? '<br>' + cycleSlotText(c.on, r.cycle_hold, r.cycle_on) : ''))
}
export const atEnd = (p: { t: string, ms: number }) => plotTime(new Date(new Date(p.t).getTime() + p.ms).toISOString())

export const isLong = (d: TimelineData) => d.view === 'long'
export const isMid = (d: TimelineData) => d.view === 'mid'
export const when = (d: TimelineData) => plotFormat(d.view === 'short' ? 'time' : 'dayDateTime')
export const reasons = (texts: (string | null | undefined)[]) => texts.map(r => (r ? '<br>' + wrapLines(r).join('<br>') : ''))

/** One part of power: a line (short view) or bars per step (mid view). */
export function powerTrace(d: TimelineData, look: Look, color: string,
  pts: { t: string, ms: number, y: number | null }[]): Trace {
  if (isMid(d)) return { ...barStyle(look, color), ...stepBars(pts) }
  return {
    mode: 'lines', ...steps(pts), ...lineStyle(look, color),
    fill: 'tozeroy', fillcolor: withAlpha(color, TINT[look] * 0.15),
  }
}
