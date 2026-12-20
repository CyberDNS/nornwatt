// The series of a device's timeline, per category, and the look of each
// part of time.  One colour per thing, always solid; how certain it is
// shows as how strong the colour is:
//   measured  full colour (a price: paid)
//   plan      a lighter tint (a price: day-ahead)
//   outlook   the lightest tint (a price: estimated)
// Power is a line in the short view (5- and 15-minute steps) and bars in the
// mid view (per hour, the outlook's bars as wide as its steps) and in the
// long view (per day).  Every value comes on its segment's steps
// (server/timeline.py); a series only picks its column.
import type { Column, Look, PriceEstimate, PriceSource, Row, Segment, SegmentKind, SeriesContext, SeriesDescriptor, TimelineData, Trace } from './types'
import { withAlpha } from '../chartTheme'
import { ENERGY_WORDS } from '../energy'
import { cycleSlotText } from '../cycle'
import { wrapLines } from '../format'
import { plotTime } from '../plotTime'

const MIN = 60_000
const HOUR = 60 * MIN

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
const sign = (ctx: SeriesContext) => (ctx.category === 'pv' ? -1 : 1)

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
const rowsOf = (d: TimelineData, kind: SegmentKind): Row[] => seg(d, kind)?.rows ?? []
/** How long a row's step is: its own (outlook) or its segment's. */
const rowMs = (s: Segment, r: Row) => (r.hours != null ? r.hours * HOUR : (s.step_minutes ?? 60) * MIN)
const has = (d: TimelineData, col: Column) => d.columns.includes(col)
/** The rows of *kind* with a value in *col*, each with its step. */
function points(d: TimelineData, kind: SegmentKind, col: Column, f = 1): { t: string, ms: number, y: number }[] {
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
function cycleTexts(d: TimelineData, rows: Row[]): string[] {
  const c = d.cycle
  return rows.map(r => (c && r.cycle_hold != null && r.cycle_on != null
    ? '<br>' + cycleSlotText(c.on, r.cycle_hold, r.cycle_on) : ''))
}
const atEnd = (p: { t: string, ms: number }) => plotTime(new Date(new Date(p.t).getTime() + p.ms).toISOString())

const isLong = (d: TimelineData) => d.view === 'long'
const isMid = (d: TimelineData) => d.view === 'mid'
const when = (d: TimelineData) => (d.view === 'short' ? '%H:%M' : '%a %d.%m. %H:%M')
const reasons = (texts: (string | null | undefined)[]) => texts.map(r => (r ? '<br>' + wrapLines(r).join('<br>') : ''))

/** One part of power: a line (short view) or bars per step (mid view). */
function powerTrace(d: TimelineData, look: Look, color: string,
  pts: { t: string, ms: number, y: number | null }[]): Trace {
  if (isMid(d)) return { ...barStyle(look, color), ...stepBars(pts) }
  return {
    mode: 'lines', ...steps(pts), ...lineStyle(look, color),
    fill: 'tozeroy', fillcolor: withAlpha(color, TINT[look] * 0.15),
  }
}

// ── always: the device's power (kW), or its energy per day (kWh) ──
export const power: SeriesDescriptor = {
  key: 'power',
  label: 'Power',
  axis: 'kw',
  always: true,
  defaultOn: () => true,
  available: d => has(d, 'kw') || has(d, 'in_kwh') || has(d, 'out_kwh'),
  build(d, ctx) {
    const color = powerColor(ctx)
    const s = sign(ctx)
    if (isLong(d)) {
      const days = rowsOf(d, 'past').filter(r => r.in_kwh != null || r.out_kwh != null)
      const [into, out] = ENERGY_WORDS[ctx.category ?? ''] ?? ['Consumed', null]
      const bars: Trace[] = []
      const x = days.map(r => plotTime(new Date(new Date(r.t).getTime() + 12 * HOUR).toISOString()))
      if (into) {
        bars.push({ type: 'bar', name: into, x, y: days.map(r => r.in_kwh ?? 0), marker: { color },
          hovertemplate: `%{x|%a %d.%m.%Y}  %{y:.2f} kWh<extra>${into}</extra>` })
      }
      if (out) {
        // Given back counts down, unless it is all the device does (a PV system).
        const down = into ? -1 : 1
        bars.push({ type: 'bar', name: out, x, y: days.map(r => down * (r.out_kwh ?? 0)),
          marker: { color: into ? withAlpha(color, 0.55) : color },
          customdata: days.map(r => r.out_kwh ?? 0),
          hovertemplate: `%{x|%a %d.%m.%Y}  %{customdata:.2f} kWh<extra>${out}</extra>` })
      }
      return bars
    }
    const out: Trace[] = []
    const measured = points(d, 'past', 'kw', s)
    if (measured.length) {
      out.push({
        name: 'Measured', ...powerTrace(d, 'measured', color, measured),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>Measured</extra>`,
      })
    }
    const planSeg = seg(d, 'plan')
    const planned = planSeg ? planSeg.rows.filter(r => r.kw != null) : []
    if (planSeg && planned.length) {
      out.push({
        name: 'Plan',
        ...powerTrace(d, 'plan', color, planned.map(r => ({ t: r.t, ms: rowMs(planSeg, r), y: s * (r.kw as number) }))),
        // The plan's reason for the step (plugins/milp_highs/explain.py).
        customdata: reasons([...planned.map(r => r.reason), null]),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW%{customdata}<extra>Plan</extra>`,
      })
    }
    if (expectedAsPlan(d)) {
      const expected = points(d, 'plan', 'forecast_kw', s)
      const texts = cycleTexts(d, rowsOf(d, 'plan').filter(r => r.forecast_kw != null))
      const name = 'Expected (not controlled)'
      const hovertemplate = `%{x|${when(d)}}  %{y:.2f} kW%{customdata}<extra>${name}</extra>`
      if (expected.length) {
        out.push({ name, ...powerTrace(d, 'plan', color, expected),
          customdata: isMid(d) ? texts : [...texts, ''], hovertemplate })
      }
    }
    let outlook = points(d, 'outlook', 'kw', s)
    // An uncontrolled device's outlook is its forecast, not a plan of Nornwatt's.
    const expectedOutlook = !outlook.length && expectedAsPlan(d)
    if (expectedOutlook) outlook = points(d, 'outlook', 'forecast_kw', s)
    if (outlook.length) {
      const label = expectedOutlook ? 'Expected (not controlled), estimated prices' : 'Outlook (estimated prices)'
      out.push({
        name: expectedOutlook ? 'Expected outlook (not controlled)' : 'Outlook', ...barStyle('outlook', color), ...stepBars(outlook),
        hovertemplate: `%{x|%a %d.%m. %H:%M}  %{y:.2f} kW<extra>${label}</extra>`,
      })
    }
    return out
  },
}

// ── on demand: what the plan wanted in the past, next to what was measured ──
export const intended: SeriesDescriptor = {
  key: 'intended',
  label: 'Plan vs. measured',
  axis: 'kw',
  defaultOn: () => false,
  available: d => !isLong(d) && has(d, 'intended_kw'),
  build(d, ctx) {
    const s = seg(d, 'past')!
    const line = steps(s.rows.map(r => ({ t: r.t, ms: rowMs(s, r),
      y: r.intended_kw == null ? null : sign(ctx) * r.intended_kw })))
    // A thin dark line over the measured power: where they part, the device did not follow.
    return [{
      name: 'Planned then', mode: 'lines', ...line, ...lineStyle('intended', ctx.colors.neutral, 1.4),
      hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>What the plan wanted</extra>`,
    }]
  },
}

/** A state of charge (%): measured, then planned (each level at the end of
 *  its step, the line starting at the last measured one), then the outlook. */
export function socTraces(d: TimelineData, col: Column, color: string, name: string): Trace[] {
  const out: Trace[] = []
  const line = (look: Look) => ({ line: { color: withAlpha(color, TINT[look]), width: 2 } })
  const measured = points(d, 'past', col)
  if (measured.length) {
    out.push({
      name, mode: 'lines', x: measured.map(p => plotTime(p.t)), y: measured.map(p => p.y), ...line('measured'),
      hovertemplate: `%{x|${when(d)}}  %{y:.0f} %<extra>${name}</extra>`,
    })
  }
  const planned = points(d, 'plan', col)
  const last = measured.at(-1)
  if (planned.length) {
    const x = planned.map(atEnd)
    const y: (number | null)[] = planned.map(p => p.y)
    if (last) { x.unshift(plotTime(planned[0].t)); y.unshift(last.y) }
    out.push({ name: `Planned ${name.toLowerCase()}`, mode: 'lines', x, y, ...line('plan'),
      hovertemplate: `%{x|${when(d)}}  %{y:.0f} %<extra>Planned ${name.toLowerCase()}</extra>` })
  }
  const ahead = points(d, 'outlook', col)
  if (ahead.length) {
    const x = ahead.map(atEnd)
    const y: (number | null)[] = ahead.map(p => p.y)
    const lastPlanned = planned.at(-1)
    if (lastPlanned) { x.unshift(atEnd(lastPlanned)); y.unshift(lastPlanned.y) }
    out.push({ name: `Outlook ${name.toLowerCase()}`, mode: 'lines', x, y, ...line('outlook'),
      hovertemplate: `%{x|%a %d.%m. %H:%M}  %{y:.0f} %<extra>Outlook ${name.toLowerCase()}</extra>` })
  }
  return out
}

// ── battery: state of charge ──
export const soc: SeriesDescriptor = {
  key: 'soc',
  label: 'State of charge',
  axis: 'pct',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'soc_pct'),
  build: (d, ctx) => socTraces(d, 'soc_pct', ctx.colors.soc, 'State of charge'),
}

// ── a charger or a car: the car's charge level and the targets of its charge plan ──
const TARGET_SOURCE: Record<string, string> = { weekly: 'Weekly target', override: 'Day override' }

/** Markers for every target of the car's charge plan in the visible range,
 *  apart from the charge level line: diamonds in the car's colour, filled
 *  for a day override and open for a weekly target; with a target above the
 *  charge limit, the limit as a faint dotted line (the part above it is
 *  charged just before the target is due). */
export function carTargetTraces(d: TimelineData, ctx: SeriesContext): Trace[] {
  const lo = new Date(d.start).getTime()
  const hi = new Date(d.end).getTime()
  const inView = (d.car_targets ?? []).filter((t) => {
    const at = new Date(t.by).getTime()
    return at >= lo && at <= hi
  })
  if (!inView.length) return []
  const limit = d.car_charge_limit_pct
  const above = limit != null && inView.some(t => t.soc_pct > limit + 0.05)
  const out: Trace[] = []
  const label = (t: { soc_pct: number, source: string }) => (TARGET_SOURCE[t.source] ?? 'Target')
    + (above && limit != null && t.soc_pct > limit + 0.05 ? ` · above the ${limit.toFixed(0)} % limit: topped off just before` : '')
  const hover = '%{x|%a %d.%m. %H:%M}  %{y:.0f} %<extra>%{customdata}</extra>'
  const color = ctx.color ?? ctx.colors.car
  if (above && limit != null) {
    out.push({ name: 'Charge limit', mode: 'lines', x: [plotTime(d.start), plotTime(d.end)], y: [limit, limit],
      line: { color: withAlpha(ctx.colors.neutral, 0.7), width: 1, dash: 'dot' },
      hovertemplate: `Charge limit ${limit.toFixed(0)} %<extra></extra>` })
  }
  // A day override and a journey's target each get their own marker; every
  // other target (the weekly plan, a day type's) is a weekly target.
  const own = ['override', 'journey']
  for (const source of ['weekly', ...own]) {
    const mine = inView.filter(t => (own.includes(t.source) ? t.source : 'weekly') === source)
    if (!mine.length) continue
    const name = source === 'override' ? 'Day override' : source === 'journey' ? 'Journey' : 'Weekly target'
    const symbol = source === 'override' ? 'diamond' : source === 'journey' ? 'star' : 'diamond-open'
    out.push({ name, mode: 'markers', x: mine.map(t => plotTime(t.by)), y: mine.map(t => t.soc_pct),
      customdata: mine.map(label),
      marker: { symbol, size: 13, color, line: { width: 2, color } },
      hovertemplate: hover })
  }
  return out
}

/** A car that is away: its expected arrival (the plan's charging starts
 *  there) as an open circle at the charge level it is expected to come home with. */
export function expectedArrivalTraces(d: TimelineData, ctx: SeriesContext): Trace[] {
  const e = d.expected
  if (!e?.from) return []
  const at = new Date(e.from).getTime()
  if (at < new Date(d.start).getTime() || at > new Date(d.end).getTime()) return []
  const how = e.probability != null ? `${Math.round(e.probability * 100)} % likely` : 'assumed'
  return [{ name: 'Expected plugged in', mode: 'markers', x: [plotTime(e.from)], y: [e.soc_pct],
    customdata: [`Expected plugged in · ${how}`],
    marker: { symbol: 'circle-open', size: 11, color: ctx.color ?? ctx.colors.car, line: { width: 2, color: ctx.color ?? ctx.colors.car } },
    hovertemplate: '%{x|%a %H:%M}  %{y:.0f} %<extra>%{customdata}</extra>' }]
}

export const carSoc: SeriesDescriptor = {
  key: 'car_soc',
  label: 'Car charge level',
  axis: 'pct',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'car_soc_pct'),
  build(d, ctx) {
    return [...socTraces(d, 'car_soc_pct', ctx.colors.soc, 'Car charge level'), ...carTargetTraces(d, ctx),
      ...expectedArrivalTraces(d, ctx)]
  },
}

// ── a load kept between two thresholds: its value (temperature) and band ──
export const temperature: SeriesDescriptor = {
  key: 'value',
  label: 'Temperature',
  axis: 'value',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'value'),
  build(d, ctx) {
    const unit = d.band?.unit ?? ''
    const name = unit === '°C' ? 'Temperature' : 'Value'
    const color = ctx.colors.soc
    const out: Trace[] = []
    const measured = points(d, 'past', 'value')
    if (measured.length) {
      out.push({ name, mode: 'lines', x: measured.map(p => plotTime(p.t)), y: measured.map(p => p.y),
        line: { color, width: 2 }, hovertemplate: `%{x|${when(d)}}  %{y:.1f} ${unit}<extra>${name}</extra>` })
    }
    const planned = points(d, 'plan', 'value')
    if (planned.length) {
      out.push({ name: `Expected ${name.toLowerCase()}`, mode: 'lines', x: planned.map(p => plotTime(p.t)),
        y: planned.map(p => p.y), line: { color: withAlpha(color, TINT.plan), width: 2 },
        hovertemplate: `%{x|${when(d)}}  %{y:.1f} ${unit}<extra>Expected</extra>` })
    }
    return out
  },
}

// ── a PV system: what the solar forecast expected ──
export const pvForecast: SeriesDescriptor = {
  key: 'pv_forecast',
  label: 'Solar forecast',
  axis: 'kw',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'pv_forecast_kw'),
  build(d, ctx) {
    const color = ctx.color ?? ctx.colors.solar
    const out: Trace[] = []
    const past = seg(d, 'past')
    if (past && past.rows.some(r => r.pv_forecast_kw != null)) {
      // Next to what was produced: a thin dark line of what the day before expected.
      out.push({ name: 'Forecast then', mode: 'lines',
        ...steps(past.rows.map(r => ({ t: r.t, ms: rowMs(past, r), y: r.pv_forecast_kw ?? null }))),
        ...lineStyle('intended', ctx.colors.neutral, 1.4),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>Forecast of the day before</extra>` })
    }
    const plan = points(d, 'plan', 'pv_forecast_kw')
    if (plan.length) {
      // Ahead the forecast is what the plan counts on: drawn as the plan.
      out.push({ name: 'Solar forecast', ...powerTrace(d, 'plan', color, plan),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>Solar forecast</extra>` })
    }
    const outlook = points(d, 'outlook', 'pv_forecast_kw')
    if (outlook.length) {
      out.push({ name: 'Solar outlook', ...barStyle('outlook', color), ...stepBars(outlook),
        hovertemplate: '%{x|%a %d.%m. %H:%M}  %{y:.2f} kW<extra>Solar forecast (outlook)</extra>' })
    }
    return out
  },
}

// ── a load: the consumption it is expected to have (its learned forecast) ──
export const forecast: SeriesDescriptor = {
  key: 'forecast',
  label: 'Expected consumption',
  axis: 'kw',
  defaultOn: () => false,
  available: d => !isLong(d) && has(d, 'forecast_kw') && !expectedAsPlan(d),
  build(d, ctx) {
    // A line in the plan's tint over the plan and the outlook, without fill:
    // it is what the plan expects, not what it controls.
    const pts = [...points(d, 'plan', 'forecast_kw'), ...points(d, 'outlook', 'forecast_kw')]
    if (!pts.length) return []
    const texts = cycleTexts(d, rowsOf(d, 'plan').filter(r => r.forecast_kw != null))
    return [{ name: 'Expected consumption', mode: 'lines', ...steps(pts), ...lineStyle('plan', powerColor(ctx), 1.6),
      customdata: [...texts, ...Array(pts.length - texts.length + 1).fill('')],
      hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW%{customdata}<extra>Expected consumption</extra>` }]
  },
}

const PRICE_NAME: Record<PriceSource, string> = {
  actual: 'Paid', day_ahead: 'Day-ahead price', estimated: 'Estimated price',
}

// ── the price: why something happens when it does ──
export const price: SeriesDescriptor = {
  key: 'price',
  label: 'Price',
  axis: 'price',
  defaultOn: d => d.tariff.variable,
  available: d => !isLong(d) && has(d, 'price'),
  build(d, ctx) {
    const color = ctx.colors.import
    const tariff = d.tariff.label ? ` · ${d.tariff.label}` : ''
    // Each step from its start to its end, one line per source; a run of
    // steps joins up, a gap (or another source) breaks the line.
    type Line = { x: string[], y: (number | null)[], range: string[], end: number | null }
    const lines: Record<PriceSource, Line> = {
      actual: { x: [], y: [], range: [], end: null },
      day_ahead: { x: [], y: [], range: [], end: null },
      estimated: { x: [], y: [], range: [], end: null },
    }
    for (const s of d.segments) {
      for (const r of s.rows) {
        if (r.price == null || !r.price_source) continue
        const l = lines[r.price_source]
        const from = new Date(r.t).getTime()
        const to = from + rowMs(s, r)
        if (l.end != null && l.end !== from) {
          l.x.push(plotTime(new Date(l.end).toISOString())); l.y.push(null); l.range.push('')
        }
        l.x.push(plotTime(r.t), plotTime(new Date(to).toISOString()))
        l.y.push(r.price * 100, r.price * 100)
        const range = priceRangeText(r)
        l.range.push(range, range)
        l.end = to
      }
    }
    return (Object.keys(lines) as PriceSource[]).filter(k => lines[k].x.length).map(k => ({
      name: PRICE_NAME[k], mode: 'lines', x: lines[k].x, y: lines[k].y,
      // Estimated: dotted, so it reads apart from the published price.
      line: { color: withAlpha(color, TINT[PRICE_LOOK[k]]), width: 1.6, ...(k === 'estimated' ? { dash: 'dot' } : {}) },
      // An estimate with a range names both its edges.
      ...(k === 'estimated' && lines[k].range.some(Boolean) ? { customdata: lines[k].range } : {}),
      hovertemplate: `%{x|${when(d)}}  %{y:.1f} ct/kWh${k === 'estimated' && lines[k].range.some(Boolean) ? '%{customdata}' : ''}`
        + `<extra>${PRICE_NAME[k]}${tariff}</extra>`,
    }))
  },
}

/** Whether a row carries the range of a learned price estimate. */
const ranged = (r: Row) => r.price_low != null && r.price_high != null

/** A price's range for its tooltip: "<br>range 54.5–65.4 ct/kWh" (empty without one). */
export const priceRangeText = (r: Row) =>
  ranged(r) ? `<br>range ${(r.price_low! * 100).toFixed(1)}–${(r.price_high! * 100).toFixed(1)} ct/kWh` : ''

/** The range 8 of 10 real prices landed in, where the learned price
 *  forecast estimated the price: shaded under the price line, per run of
 *  steps (a gap breaks it). */
export const priceRange: SeriesDescriptor = {
  key: 'price_range',
  label: 'Price range',
  axis: 'price',
  defaultOn: () => true,
  available: d => !isLong(d) && d.segments.some(s => s.rows.some(ranged)),
  build(d, ctx) {
    const runs: { x: string[], low: number[], high: number[] }[] = []
    let end: number | null = null
    for (const s of d.segments) {
      for (const r of s.rows) {
        if (!ranged(r)) { end = null; continue }
        const from = new Date(r.t).getTime()
        const to = from + rowMs(s, r)
        if (end == null || end !== from) runs.push({ x: [], low: [], high: [] })
        const run = runs.at(-1)!
        run.x.push(plotTime(r.t), plotTime(new Date(to).toISOString()))
        run.low.push(r.price_low! * 100, r.price_low! * 100)
        run.high.push(r.price_high! * 100, r.price_high! * 100)
        end = to
      }
    }
    const fill = withAlpha(ctx.colors.import, 0.16)
    return runs.flatMap(run => [
      { name: 'Price range', mode: 'lines', x: run.x, y: run.low, line: { width: 0 }, hoverinfo: 'skip' },
      { name: 'Where 8 of 10 prices landed', mode: 'lines', x: run.x, y: run.high, line: { width: 0 },
        fill: 'tonexty', fillcolor: fill, hoverinfo: 'skip' },
    ])
  },
}

/** How the estimated prices were made, in a sentence (empty without any). */
export const PRICE_ESTIMATE: Record<PriceEstimate, string> = {
  spot_forecast: 'Dotted: estimated by the learned price forecast; 8 of 10 of its estimates landed inside the shaded range.',
  spot_weekly_mean: 'Dotted: estimated from the mean of the last week, until the price forecast is fitted.',
  weekly_mean: 'Dotted: estimated from the mean of the last week.',
  daily_repeat: 'Dotted: estimated by repeating the last day, flattened.',
}

/** What the timeline says about its estimated prices: how they were made
 *  (empty when no price shown is estimated). */
export function priceEstimateNote(d: TimelineData): string {
  if (isLong(d) || !d.segments.some(s => s.rows.some(r => r.price_source === 'estimated' && r.price != null))) return ''
  const note = d.tariff.estimate ? PRICE_ESTIMATE[d.tariff.estimate] : undefined
  if (!note) return 'Dotted: estimated, not published yet.'
  // The range is only mentioned where it is drawn.
  return d.tariff.estimate === 'spot_forecast' && !priceRange.available(d)
    ? 'Dotted: estimated by the learned price forecast.'
    : note
}

// ── a group: the Combined lane ──

const KINDS: [SegmentKind, Look][] = [['past', 'measured'], ['plan', 'plan'], ['outlook', 'outlook']]

/** The group's power: the devices stacked in their colours (charging up,
 *  discharging down), each part of time in its tint. */
export const combinedPower: SeriesDescriptor = {
  key: 'power',
  label: 'Power',
  axis: 'kw',
  always: true,
  defaultOn: () => true,
  available: d => has(d, 'kw') || has(d, 'in_kwh') || has(d, 'out_kwh'),
  build(d, ctx) {
    const parts = ctx.parts ?? []
    const out: Trace[] = []
    if (isLong(d)) {
      const days = rowsOf(d, 'past')
      const x = days.map(r => plotTime(new Date(new Date(r.t).getTime() + 12 * HOUR).toISOString()))
      const [into, given] = ENERGY_WORDS[ctx.category ?? ''] ?? ['Consumed', null]
      for (const p of parts) {
        const y = days.map(r => r.parts?.[p.id] ?? 0)
        if (y.some(v => v)) {
          out.push({ type: 'bar', name: p.label, x, y, marker: { color: p.color },
            hovertemplate: `%{x|%a %d.%m.%Y}  %{y:.2f} kWh<extra>${p.label} · ${into ?? 'Consumed'}</extra>` })
        }
        const down = days.map(r => -(r.parts_out?.[p.id] ?? 0))
        if (given && down.some(v => v)) {
          out.push({ type: 'bar', name: p.label, x, y: down, marker: { color: withAlpha(p.color, 0.55) },
            customdata: down.map(v => -v),
            hovertemplate: `%{x|%a %d.%m.%Y}  %{customdata:.2f} kWh<extra>${p.label} · ${given}</extra>` })
        }
      }
      return out
    }
    for (const [kind, look] of KINDS) {
      const s = seg(d, kind)
      if (!s) continue
      for (const p of parts) {
        const pts = s.rows.map(r => ({ t: r.t, ms: rowMs(s, r), y: r.parts?.[p.id] ?? null }))
        if (!pts.some(q => q.y)) continue
        const hover = `%{x|${when(d)}}  %{y:.2f} kW<extra>${p.label}</extra>`
        if (isMid(d) || kind === 'outlook') {
          out.push({ name: p.label, ...barStyle(look, p.color), ...stepBars(pts), hovertemplate: hover })
          continue
        }
        // Lines stacked on each other: what is drawn (charging) above zero,
        // what is given back below it, each in a stack of its own.
        for (const [dir, f] of [['+', (v: number) => Math.max(v, 0)], ['-', (v: number) => Math.min(v, 0)]] as const) {
          const ys = pts.map(q => (q.y == null ? 0 : f(q.y)))
          if (!ys.some(v => v)) continue
          const line = steps(pts.map((q, i) => ({ ...q, y: ys[i] })))
          out.push({
            name: p.label, mode: 'lines', ...line, stackgroup: `${kind}${dir}`,
            line: { color: withAlpha(p.color, TINT[look]), width: 0.8, shape: 'hv' },
            fillcolor: withAlpha(p.color, TINT[look] * 0.7), hovertemplate: hover,
          })
        }
      }
    }
    return out
  },
}

/** The batteries together: what they store of what they can hold. */
export const combinedSoc: SeriesDescriptor = {
  ...soc,
  build: (d, ctx) => socTraces(d, 'soc_pct', ctx.colors.soc, 'State of charge'),
}

/** The series of the Combined lane of a group. */
export const COMBINED: SeriesDescriptor[] = [combinedPower, combinedSoc]

/** The layers of each type of device besides its power, in drawing order.
 *  Which are on at first is up to each series (``defaultOn``): power always,
 *  a device's own level (state of charge, car charge level and target,
 *  temperature, solar forecast) on, plan vs. measured and the expected
 *  consumption on demand, the price on with a variable tariff.  New device
 *  types only list theirs here. */
export const LAYERS: Record<string, SeriesDescriptor[]> = {
  battery: [soc],
  charger: [carSoc],
  vehicle: [carSoc],
  thermal_load: [temperature, forecast],
  pv: [pvForecast],
  meter: [],
  // Any other load.
  other: [forecast],
}

/** The series of a device's lane (without the price, which is drawn once). */
export function laneSeries(category: string | null | undefined): SeriesDescriptor[] {
  return [power, intended, ...(LAYERS[category ?? ''] ?? LAYERS.other)]
}

/** The series of a device of *category* on a page of its own, the price last. */
export function seriesFor(category: string | null | undefined): SeriesDescriptor[] {
  return [...laneSeries(category), price]
}

// ── the whole house (/api/timeline/house): the Home page ──
// Consumption, the batteries, solar and the price are different kinds of
// quantity, so each has its own place: the consumption stacked by what it
// is for with solar as a line over it (the part under the line is what
// solar covers: the house takes solar first, what is left charges the
// batteries or goes to the grid), then the batteries (charging up,
// discharging down, their level on the right), the price in the strip
// below.  The grid (import and export) is a layer that is off at first.
// The long view is the same lanes as energy per day.

/** One part of a stack: where its value comes from, its colour, up or down. */
export interface HousePart {
  key: string
  label: string
  color: string
  /** The value of a row (kW, or kWh per day in the long view); null: none. */
  value: (r: Row, long: boolean) => number | null
}

const num = (v: unknown): number | null => (typeof v === 'number' ? v : null)
const col = (kw: string, kwh: string, f = 1) => (r: Row, long: boolean) => {
  const v = num(r[long ? kwh : kw])
  return v == null ? null : f * v
}
const pos = (v: number | null) => (v == null ? null : Math.max(v, 0))
const neg = (v: number | null) => (v == null ? null : Math.min(v, 0))

export const housePart = {
  household: (c: Record<string, string>): HousePart => ({ key: 'household', label: 'Household', color: c.home, value: col('household_kw', 'household_kwh') }),
  heating: (c: Record<string, string>): HousePart => ({ key: 'heating', label: 'Heating and cooling', color: c.heating, value: col('heating_cooling_kw', 'heating_cooling_kwh') }),
  cars: (c: Record<string, string>): HousePart => ({ key: 'cars', label: 'Cars', color: c.car, value: col('mobility_kw', 'mobility_kwh') }),
  solar: (c: Record<string, string>): HousePart => ({ key: 'solar', label: 'Solar', color: c.solar, value: col('solar_kw', 'solar_kwh') }),
  charge: (c: Record<string, string>, f = 1): HousePart => ({ key: 'charge', label: 'Battery charging', color: c.battery,
    value: (r, long) => { const v = long ? num(r.charge_kwh) : pos(num(r.battery_kw)); return v == null ? null : f * v } }),
  discharge: (c: Record<string, string>, f = 1): HousePart => ({ key: 'discharge', label: 'Battery discharging', color: c.battery,
    value: (r, long) => { const v = long ? num(r.discharge_kwh) : neg(num(r.battery_kw)); return v == null ? null : f * Math.abs(v) } }),
  imported: (c: Record<string, string>, f = 1): HousePart => ({ key: 'import', label: 'From the grid', color: c.gridImport, value: col('import_kw', 'import_kwh', f) }),
  exported: (c: Record<string, string>, f = 1): HousePart => ({ key: 'export', label: 'To the grid', color: c.gridExport, value: col('export_kw', 'export_kwh', f) }),
}

/** Whether a part has a value other than zero somewhere. */
export function partHasData(d: TimelineData, p: HousePart): boolean {
  const long = isLong(d)
  return d.segments.some(s => s.rows.some(r => Math.abs(p.value(r, long) ?? 0) > 0.005))
}

/** Parts stacked on each other: per part of time, bars (mid and long view,
 *  the outlook) or areas (short view), positive up and negative down, each
 *  in the tint of its part of time. */
export function stackTraces(d: TimelineData, parts: HousePart[], stack: string): Trace[] {
  const long = isLong(d)
  const out: Trace[] = []
  const unit = long ? 'kWh' : 'kW'
  const at = long ? '%a %d.%m.%Y' : when(d)
  for (const [kind, look] of KINDS) {
    const s = seg(d, kind)
    if (!s) continue
    for (const p of parts) {
      // A step without a value (nothing measured yet) is left out, not drawn as zero.
      const pts = s.rows.map(r => ({ t: r.t, ms: rowMs(s, r), y: p.value(r, long) })).filter(q => q.y != null)
      if (!pts.some(q => q.y)) continue
      const tag = kind === 'past' ? p.label : `${p.label}, ${kind === 'plan' ? 'plan' : 'outlook'}`
      // Down is shown as down; the hover says how much.
      const hover = { customdata: pts.map(q => (q.y == null ? null : Math.abs(q.y))),
        hovertemplate: `%{x|${at}}  %{customdata:.2f} ${unit}<extra>${tag}</extra>` }
      if (long || isMid(d) || kind === 'outlook') {
        out.push({ name: p.label, ...barStyle(look, p.color), ...stepBars(pts), ...hover })
        continue
      }
      const dir = pts.some(q => (q.y ?? 0) < 0) ? '-' : '+'
      const line = steps(pts.map(q => ({ ...q, y: q.y ?? 0 })))
      out.push({
        name: p.label, mode: 'lines', ...line, stackgroup: `${stack}${kind}${dir}`,
        line: { color: withAlpha(p.color, TINT[look]), width: 0.8, shape: 'hv' },
        fillcolor: withAlpha(p.color, TINT[look] * 0.7),
        customdata: [...hover.customdata, hover.customdata.at(-1)], hovertemplate: hover.hovertemplate,
      })
    }
  }
  return out
}

/** A part as a line over the lane (solar over the consumption, the grid):
 *  each part of time in its tint. */
export function partLine(d: TimelineData, p: HousePart, width = 2): Trace[] {
  const long = isLong(d)
  const out: Trace[] = []
  const unit = long ? 'kWh' : 'kW'
  for (const [kind, look] of KINDS) {
    const s = seg(d, kind)
    if (!s) continue
    const pts = s.rows.map(r => ({ t: r.t, ms: rowMs(s, r), y: p.value(r, long) }))
    if (!pts.some(q => q.y)) continue
    out.push({ name: p.label, mode: 'lines', ...steps(pts), ...lineStyle(look, p.color, width),
      hovertemplate: `%{x|${long ? '%a %d.%m.%Y' : when(d)}}  %{y:.2f} ${unit}<extra>${p.label}</extra>` })
  }
  return out
}

const stacked = (key: string, label: string, parts: (c: Record<string, string>) => HousePart[]): SeriesDescriptor => ({
  key, label, axis: 'kw', always: true, defaultOn: () => true,
  available: d => parts({}).some(p => partHasData(d, p)),
  build: (d, ctx) => stackTraces(d, parts(ctx.colors).filter(p => partHasData(d, p)), key),
})

/** The consumption, stacked by what it is for. */
export const houseConsumption = stacked('consumption', 'Consumption', c => [housePart.household(c), housePart.heating(c), housePart.cars(c)])
/** The batteries: charging up, discharging down. */
export const houseBattery = stacked('battery', 'Battery', c => [housePart.charge(c), housePart.discharge(c, -1)])

/** Solar as a line over the consumption: the part under it is what solar covers. */
export const houseSolarLine: SeriesDescriptor = {
  key: 'solar_line', label: 'Solar', axis: 'kw', always: true, defaultOn: () => true,
  available: d => partHasData(d, housePart.solar({})),
  build: (d, ctx) => partLine(d, housePart.solar(ctx.colors), 2.8),
}

/** The batteries' state of charge (stored / capacity), on the right. */
export const houseSoc: SeriesDescriptor = {
  key: 'soc', label: 'State of charge', axis: 'pct', always: true, defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'soc_pct'),
  build: (d, ctx) => socTraces(d, 'soc_pct', ctx.colors.soc, 'State of charge'),
}

/** The grid: import up, export down, as lines over the lane; off at first. */
export const houseGrid: SeriesDescriptor = {
  key: 'grid', label: 'Grid', axis: 'kw', defaultOn: () => false,
  available: d => partHasData(d, housePart.imported({})) || partHasData(d, housePart.exported({})),
  build: (d, ctx) => [...partLine(d, housePart.imported(ctx.colors), 1.6), ...partLine(d, housePart.exported(ctx.colors, -1), 1.6)],
}

/** A fixed price: one figure, not a line. */
export function fixedPrice(values: number[]): number | null {
  if (!values.length) return null
  return Math.max(...values) - Math.min(...values) < 1e-6 ? values[0] : null
}

/** The house's prices: the default tariff's (paid, day-ahead, estimated)
 *  and one line per other tariff whose price varies; a tariff whose price
 *  does not change is named with its price instead (``priceNote``). */
export const housePrice: SeriesDescriptor = {
  ...price,
  build(d, ctx) {
    const out = price.build(d, ctx)
    for (const [i, t] of (d.tariffs ?? []).filter(t => !t.default).entries()) {
      const values = d.segments.flatMap(s => s.rows.map(r => r.prices?.[t.id]).filter((v): v is number => v != null))
      if (!values.length || fixedPrice(values) != null) continue
      const color = i === 0 ? ctx.colors.importAlt : ctx.colors.neutral
      const x: string[] = []
      const y: (number | null)[] = []
      for (const s of d.segments) {
        for (const r of s.rows) {
          const v = r.prices?.[t.id]
          x.push(plotTime(r.t), plotTime(new Date(new Date(r.t).getTime() + rowMs(s, r)).toISOString()))
          y.push(v == null ? null : v * 100, v == null ? null : v * 100)
        }
      }
      out.push({ name: t.label, mode: 'lines', x, y, line: { color, width: 1.4, dash: 'dot' },
        hovertemplate: `%{x|${when(d)}}  %{y:.1f} ct/kWh<extra>${t.label}</extra>` })
    }
    return out
  },
}

/** What the price strip says besides its lines: the tariffs, a fixed one with its price. */
export function priceNote(d: TimelineData): string {
  const parts = (d.tariffs ?? []).map((t) => {
    if (t.default) return t.label
    const values = d.segments.flatMap(s => s.rows.map(r => r.prices?.[t.id]).filter((v): v is number => v != null))
    const fixed = fixedPrice(values)
    return fixed != null ? `${t.label} ${(fixed * 100).toFixed(2)} ct, fixed` : `${t.label} (dotted)`
  })
  return parts.join(' · ')
}

/** A lane of the house: its key, title and series; px: its height on a
 *  desktop and on a phone. */
export interface HouseLaneSpec {
  key: string
  title: string
  descriptors: SeriesDescriptor[]
  px: [number, number]
}

/** The house split by group (the Plan page): the household and solar,
 *  then the batteries, the cars and heating and cooling, each in a lane of
 *  its own, so nothing is counted twice.  *groups*: the kinds of device the
 *  installation has (a lane for each even when it does nothing in the
 *  range); a kind with data counts too.  Solar is a line over the
 *  household, the grid a layer. */
export type PlanGroup = 'battery' | 'cars' | 'heating'

export const householdConsumption = stacked('household', 'Household', c => [housePart.household(c)])
export const carsPower = stacked('cars', 'Cars', c => [housePart.cars(c)])
export const heatingPower = stacked('heating', 'Heating and cooling', c => [housePart.heating(c)])

export const PLAN_GROUP_LINKS: Record<PlanGroup, string> = { battery: '/batteries', cars: '/cars', heating: '/heating' }

export interface PlanLaneSpec extends HouseLaneSpec { to?: string }

export function planLanes(d: TimelineData, groups: PlanGroup[] = []): PlanLaneSpec[] {
  const has = (g: PlanGroup, s: SeriesDescriptor) => groups.includes(g) || s.available(d)
  const out: PlanLaneSpec[] = [
    { key: 'household', title: 'Household and solar', descriptors: [householdConsumption, houseSolarLine, houseGrid], px: [150, 110] },
  ]
  if (has('battery', houseBattery)) {
    out.push({ key: 'battery', title: 'Batteries', to: PLAN_GROUP_LINKS.battery, descriptors: [houseBattery, houseSoc], px: [110, 80] })
  }
  if (has('cars', carsPower)) {
    out.push({ key: 'cars', title: 'Cars', to: PLAN_GROUP_LINKS.cars, descriptors: [carsPower], px: [90, 70] })
  }
  if (has('heating', heatingPower)) {
    out.push({ key: 'heating', title: 'Heating and cooling', to: PLAN_GROUP_LINKS.heating, descriptors: [heatingPower], px: [90, 70] })
  }
  return out
}

/** The lanes of the house that have something to show in *d*: the
 *  consumption with solar always, the batteries when there are any. */
export function houseLanes(d: TimelineData): HouseLaneSpec[] {
  const lanes: HouseLaneSpec[] = [
    { key: 'consumption', title: 'Consumption and solar', descriptors: [houseConsumption, houseSolarLine, houseGrid], px: [190, 140] },
    { key: 'battery', title: 'Battery', descriptors: [houseBattery, houseSoc], px: [110, 80] },
  ]
  return lanes.filter((l, i) => i === 0 || l.descriptors.some(s => s.always && s.available(d)))
}
