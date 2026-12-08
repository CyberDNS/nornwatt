// The series of a device's timeline, per category, and the look of each
// segment of time.  One colour per thing, always solid; how certain it is
// shows as how strong the colour is:
//   measured  full colour
//   plan      a lighter tint
//   outlook   the lightest tint (estimated prices, less certain)
// Power is a line in the short view (5- and 15-minute steps) and bars in the
// mid view (per hour, the outlook's bars as wide as its steps) and in the
// long view (per day).
import type { DayEnergy, MeasuredPoint, Segment, SeriesContext, SeriesDescriptor, TimelineData, Trace } from './types'
import { withAlpha } from '../chartTheme'
import { ENERGY_WORDS } from '../energy'
import { wrapLines } from '../format'
import { plotTime } from '../plotTime'

const MIN = 60_000
const HOUR = 60 * MIN

/** How strong a segment's colour is. */
export const TINT: Record<Segment, number> = { measured: 1, intended: 1, plan: 0.5, outlook: 0.25 }

/** The colour of a device's power, by what it is. */
export function powerColor(ctx: SeriesContext): string {
  switch (ctx.category) {
    case 'pv': return ctx.colors.solar
    case 'charger': case 'vehicle': return ctx.colors.car
    case 'thermal_load': return ctx.colors.heating
    case 'meter': return ctx.colors.import
    default: return ctx.colors.battery
  }
}

/** Production counts down in the data (load convention); a PV system's
 *  timeline shows what it produced, upwards. */
const sign = (ctx: SeriesContext) => (ctx.category === 'pv' ? -1 : 1)

/** A solid line in the tint of *segment*. */
export function lineStyle(segment: Segment, color: string, width = 1.8): Trace {
  return { line: { color: withAlpha(color, TINT[segment]), width, shape: 'hv' } }
}

/** Bars in the tint of *segment*. */
export function barStyle(segment: Segment, color: string): Trace {
  return { type: 'bar', marker: { color: withAlpha(color, TINT[segment] * 0.85), line: { width: 0 } } }
}

/** Steps as a line: each value holds until the next, the last one for *stepMs*. */
export function steps(points: { t: string, y: number | null }[], stepMs: number): { x: string[], y: (number | null)[] } {
  const x = points.map(p => plotTime(p.t))
  const y = points.map(p => p.y)
  const last = points.at(-1)
  if (last) {
    x.push(plotTime(new Date(new Date(last.t).getTime() + stepMs).toISOString()))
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

const stepMs = (d: TimelineData) => d.step_minutes * MIN
const planStepMs = (d: TimelineData) => (d.view === 'short' ? (d.plan_step_minutes ?? 15) : 60) * MIN
const isLong = (d: TimelineData) => d.view === 'long'
const isMid = (d: TimelineData) => d.view === 'mid'
const rows = (d: TimelineData) => d.measured as MeasuredPoint[]
const when = (d: TimelineData) => (d.view === 'short' ? '%H:%M' : '%a %d.%m. %H:%M')
const reasons = (texts: (string | null)[]) => texts.map(r => (r ? '<br>' + wrapLines(r).join('<br>') : ''))

/** One segment of power: a line (short view) or bars per step (mid view). */
function powerTrace(d: TimelineData, segment: Segment, color: string,
  points: { t: string, y: number | null }[], ms: number): Trace {
  if (isMid(d)) return { ...barStyle(segment, color), ...stepBars(points.map(p => ({ ...p, ms }))) }
  return {
    mode: 'lines', ...steps(points, ms), ...lineStyle(segment, color),
    fill: 'tozeroy', fillcolor: withAlpha(color, TINT[segment] * 0.15),
  }
}

// ── always: the device's power (kW), or its energy per day (kWh) ──
export const power: SeriesDescriptor = {
  key: 'power',
  label: 'Power',
  axis: 'kw',
  always: true,
  defaultOn: () => true,
  available: d => d.measured.length > 0 || d.plan.length > 0 || d.outlook.length > 0,
  build(d, ctx) {
    const color = powerColor(ctx)
    const s = sign(ctx)
    if (isLong(d)) {
      const days = d.measured as DayEnergy[]
      const [into, out] = ENERGY_WORDS[ctx.category ?? ''] ?? ['Consumed', null]
      const bars: Trace[] = []
      const x = days.map(r => plotTime(new Date(new Date(r.t).getTime() + 12 * HOUR).toISOString()))
      if (into) {
        bars.push({ type: 'bar', name: into, x, y: days.map(r => r.in_kwh), marker: { color },
          hovertemplate: `%{x|%a %d.%m.%Y}  %{y:.2f} kWh<extra>${into}</extra>` })
      }
      if (out) {
        // Given back counts down, unless it is all the device does (a PV system).
        const down = into ? -1 : 1
        bars.push({ type: 'bar', name: out, x, y: days.map(r => down * r.out_kwh),
          marker: { color: into ? withAlpha(color, 0.55) : color },
          customdata: days.map(r => r.out_kwh),
          hovertemplate: `%{x|%a %d.%m.%Y}  %{customdata:.2f} kWh<extra>${out}</extra>` })
      }
      return bars
    }
    const out: Trace[] = []
    const measured = rows(d).filter(r => r.kw != null)
    if (measured.length) {
      out.push({
        name: 'Measured',
        ...powerTrace(d, 'measured', color, measured.map(r => ({ t: r.t, y: s * (r.kw as number) })), stepMs(d)),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>Measured</extra>`,
      })
    }
    if (d.plan.length) {
      const points = d.plan.map(p => ({ t: p.t, y: s * p.kw }))
      out.push({
        name: 'Plan', ...powerTrace(d, 'plan', color, points, planStepMs(d)),
        // The plan's reason for the step (plugins/milp_highs/explain.py).
        customdata: reasons([...d.plan.map(p => p.reason), null]),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW%{customdata}<extra>Plan</extra>`,
      })
    }
    if (d.outlook.length) {
      out.push({
        name: 'Outlook', ...barStyle('outlook', color),
        ...stepBars(d.outlook.map(o => ({ t: o.t, ms: o.hours * HOUR, y: s * o.kw }))),
        hovertemplate: '%{x|%a %d.%m. %H:%M}  %{y:.2f} kW<extra>Outlook (estimated prices)</extra>',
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
  available: d => !isLong(d) && d.intended.some(p => p.kw != null),
  build(d, ctx) {
    const line = steps(d.intended.map(p => ({ t: p.t, y: p.kw == null ? null : sign(ctx) * p.kw })),
      d.view === 'short' ? 15 * MIN : HOUR)
    // A thin dark line over the measured power: where they part, the device did not follow.
    return [{
      name: 'Planned then', mode: 'lines', ...line, ...lineStyle('intended', ctx.colors.neutral, 1.4),
      hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>What the plan wanted</extra>`,
    }]
  },
}

// ── battery: state of charge ──
export const soc: SeriesDescriptor = {
  key: 'soc',
  label: 'State of charge',
  axis: 'pct',
  defaultOn: () => true,
  available: d => !isLong(d) && (rows(d).some(r => r.soc_pct != null) || d.plan.some(p => p.soc_pct != null)),
  build(d, ctx) {
    const color = ctx.colors.home
    const out: Trace[] = []
    const line = (segment: Segment) => ({ line: { color: withAlpha(color, TINT[segment]), width: 2 } })
    const measured = rows(d).filter(r => r.soc_pct != null)
    if (measured.length) {
      out.push({
        name: 'State of charge', mode: 'lines', x: measured.map(r => plotTime(r.t)), y: measured.map(r => r.soc_pct),
        ...line('measured'),
        hovertemplate: `%{x|${when(d)}}  %{y:.0f} %<extra>State of charge</extra>`,
      })
    }
    // A planned level is the one at the end of its step; the line starts at the last measured one.
    const atEnd = (t: string, ms: number) => plotTime(new Date(new Date(t).getTime() + ms).toISOString())
    const planned = d.plan.filter(p => p.soc_pct != null)
    const last = measured.at(-1)
    if (planned.length) {
      const x = planned.map(p => atEnd(p.t, planStepMs(d)))
      const y = planned.map(p => p.soc_pct)
      if (last) { x.unshift(plotTime(d.plan[0].t)); y.unshift(last.soc_pct) }
      out.push({ name: 'Planned state of charge', mode: 'lines', x, y, ...line('plan'),
        hovertemplate: `%{x|${when(d)}}  %{y:.0f} %<extra>Planned state of charge</extra>` })
    }
    const ahead = d.outlook.filter(o => o.soc_pct != null)
    if (ahead.length) {
      const x = ahead.map(o => atEnd(o.t, o.hours * HOUR))
      const y = ahead.map(o => o.soc_pct)
      const lastPlanned = planned.at(-1)
      if (lastPlanned) { x.unshift(atEnd(lastPlanned.t, planStepMs(d))); y.unshift(lastPlanned.soc_pct) }
      out.push({ name: 'Outlook state of charge', mode: 'lines', x, y, ...line('outlook'),
        hovertemplate: '%{x|%a %d.%m. %H:%M}  %{y:.0f} %<extra>Outlook state of charge</extra>' })
    }
    return out
  },
}

// ── a load kept between two thresholds: its value (temperature) and band ──
export const temperature: SeriesDescriptor = {
  key: 'value',
  label: 'Temperature',
  axis: 'value',
  defaultOn: () => true,
  available: d => !isLong(d) && d.value != null && (d.value.measured.length > 0 || d.value.planned.length > 0),
  build(d, ctx) {
    const v = d.value!
    const unit = v.unit ?? ''
    const name = unit === '°C' ? 'Temperature' : 'Value'
    const color = ctx.colors.home
    const out: Trace[] = []
    if (v.measured.length) {
      out.push({ name, mode: 'lines', x: v.measured.map(p => plotTime(p.t)), y: v.measured.map(p => p.v),
        line: { color, width: 2 }, hovertemplate: `%{x|${when(d)}}  %{y:.1f} ${unit}<extra>${name}</extra>` })
    }
    if (v.planned.length) {
      out.push({ name: `Expected ${name.toLowerCase()}`, mode: 'lines', x: v.planned.map(p => plotTime(p.t)),
        y: v.planned.map(p => p.v), line: { color: withAlpha(color, TINT.plan), width: 2 },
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
  available: d => !isLong(d) && d.pv_forecast != null
    && (d.pv_forecast.past.length + d.pv_forecast.plan.length + d.pv_forecast.outlook.length) > 0,
  build(d, ctx) {
    const f = d.pv_forecast!
    const color = ctx.colors.solar
    const out: Trace[] = []
    const fine = d.view === 'short' ? 15 * MIN : HOUR
    if (f.past.length) {
      // Next to what was produced: a thin dark line of what the day before expected.
      out.push({ name: 'Forecast then', mode: 'lines', ...steps(f.past.map(p => ({ t: p.t, y: p.kw })), fine),
        ...lineStyle('intended', ctx.colors.neutral, 1.4),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>Forecast of the day before</extra>` })
    }
    if (f.plan.length) {
      // Ahead the forecast is what the plan counts on: drawn as the plan.
      out.push({ name: 'Solar forecast', ...powerTrace(d, 'plan', color, f.plan.map(p => ({ t: p.t, y: p.kw })), fine),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>Solar forecast</extra>` })
    }
    if (f.outlook.length) {
      out.push({ name: 'Solar outlook', ...barStyle('outlook', color),
        ...stepBars(f.outlook.map(o => ({ t: o.t, ms: o.hours * HOUR, y: o.kw }))),
        hovertemplate: '%{x|%a %d.%m. %H:%M}  %{y:.2f} kW<extra>Solar forecast (outlook)</extra>' })
    }
    return out
  },
}

// ── the price: why something happens when it does ──
export const price: SeriesDescriptor = {
  key: 'price',
  label: 'Price',
  axis: 'price',
  defaultOn: d => d.price.variable,
  available: d => !isLong(d)
    && (d.price.measured.length + d.price.day_ahead.length + d.price.outlook.length) > 0,
  build(d, ctx) {
    const color = ctx.colors.import
    const ct = (v: number | null) => (v == null ? null : v * 100)
    const tariff = d.price.tariff_label ? ` · ${d.price.tariff_label}` : ''
    const out: Trace[] = []
    const slot = (d.view === 'short' ? 15 : 60) * MIN
    if (d.price.measured.length) {
      out.push({ name: 'Paid', mode: 'lines', ...steps(d.price.measured.map(p => ({ t: p.t, y: ct(p.price) })), slot),
        ...lineStyle('measured', color, 1.6),
        hovertemplate: `%{x|${when(d)}}  %{y:.1f} ct/kWh<extra>Price${tariff}</extra>` })
    }
    // Ahead: the published price as the plan, an estimated one as the outlook.
    // A step holds until the next one, so each run ends on the next run's first point.
    const ahead = d.price.day_ahead
    if (ahead.length) {
      const all = steps(ahead.map(p => ({ t: p.t, y: ct(p.price) })), slot)
      const lastEstimated = !!ahead.at(-1)?.estimated
      const part = (estimated: boolean) => [
        ...ahead.map((p, i) => (!!p.estimated === estimated || (i > 0 && !!ahead[i - 1].estimated === estimated)
          ? ct(p.price) : null)),
        lastEstimated === estimated ? all.y.at(-1) ?? null : null,
      ]
      const firm = part(false)
      const est = part(true)
      if (firm.some(v => v != null)) {
        out.push({ name: 'Day-ahead price', mode: 'lines', x: all.x, y: firm, ...lineStyle('plan', color, 1.6),
          hovertemplate: `%{x|${when(d)}}  %{y:.1f} ct/kWh<extra>Day-ahead price${tariff}</extra>` })
      }
      if (est.some(v => v != null)) {
        out.push({ name: 'Estimated price', mode: 'lines', x: all.x, y: est, ...lineStyle('outlook', color, 1.6),
          hovertemplate: `%{x|${when(d)}}  %{y:.1f} ct/kWh<extra>Estimated price${tariff}</extra>` })
      }
    }
    if (d.price.outlook.length) {
      const o = d.price.outlook
      const x = o.flatMap(p => [p.t, new Date(new Date(p.t).getTime() + p.hours * HOUR).toISOString()]).map(plotTime)
      out.push({ name: 'Outlook price', mode: 'lines', x, y: o.flatMap(p => [ct(p.price), ct(p.price)]),
        ...lineStyle('outlook', color, 1.6),
        hovertemplate: `%{x|%a %d.%m. %H:%M}  %{y:.1f} ct/kWh<extra>Estimated price (outlook)${tariff}</extra>` })
    }
    return out
  },
}

/** The series of a device of *category*, in drawing order. New device
 *  types only list theirs here. */
export function seriesFor(category: string | null | undefined): SeriesDescriptor[] {
  const list = [power, intended]
  if (category === 'battery') list.push(soc)
  if (category === 'thermal_load') list.push(temperature)
  if (category === 'pv') list.push(pvForecast)
  list.push(price)
  return list
}
