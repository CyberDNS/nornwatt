// The series of one device, per category.
import type { Column, Look, SeriesContext, SeriesDescriptor, TimelineData, Trace } from '../types'
import { withAlpha } from '../../chartTheme'
import { energyWords } from '../../energy'
import { t } from '../../../i18n'
import { fmt, shownUnit, toShownIn } from '../../format'
import { hoverX, plotTime } from '../../plotTime'
import { HOUR, TINT, atEnd, barStyle, cycleTexts, expectedAsPlan, has, isLong, isMid, lineStyle, points, powerColor, powerTrace, reasons, rowMs, rowsOf, seg, sign, stepBars, steps, when } from './primitives'

// ── always: the device's power (kW), or its energy per day (kWh) ──
export const power: SeriesDescriptor = {
  key: 'power',
  get label() { return t('timeline.layer.power') },
  axis: 'kw',
  always: true,
  defaultOn: () => true,
  available: d => has(d, 'kw') || has(d, 'in_kwh') || has(d, 'out_kwh'),
  build(d, ctx) {
    const color = powerColor(ctx)
    const s = sign(ctx)
    if (isLong(d)) {
      const days = rowsOf(d, 'past').filter(r => r.in_kwh != null || r.out_kwh != null)
      const [into, out] = energyWords(ctx.category)
      const bars: Trace[] = []
      const x = days.map(r => plotTime(new Date(new Date(r.t).getTime() + 12 * HOUR).toISOString()))
      if (into) {
        bars.push({ type: 'bar', name: into, x, y: days.map(r => r.in_kwh ?? 0), marker: { color },
          hovertemplate: `${hoverX('dayDateYear')}  %{y:.2f} kWh<extra>${into}</extra>` })
      }
      if (out) {
        // Given back counts down, unless it is all the device does (a PV system).
        const down = into ? -1 : 1
        bars.push({ type: 'bar', name: out, x, y: days.map(r => down * (r.out_kwh ?? 0)),
          marker: { color: into ? withAlpha(color, 0.55) : color },
          customdata: days.map(r => r.out_kwh ?? 0),
          hovertemplate: `${hoverX('dayDateYear')}  %{customdata:.2f} kWh<extra>${out}</extra>` })
      }
      return bars
    }
    const out: Trace[] = []
    const measured = points(d, 'past', 'kw', s)
    if (measured.length) {
      const name = t('timeline.series.measured')
      out.push({
        name, ...powerTrace(d, 'measured', color, measured),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>${name}</extra>`,
      })
    }
    const planSeg = seg(d, 'plan')
    const planned = planSeg ? planSeg.rows.filter(r => r.kw != null) : []
    if (planSeg && planned.length) {
      const name = t('timeline.series.plan')
      out.push({
        name,
        ...powerTrace(d, 'plan', color, planned.map(r => ({ t: r.t, ms: rowMs(planSeg, r), y: s * (r.kw as number) }))),
        // The plan's reason for the step (plugins/milp_highs/explain.py).
        customdata: reasons([...planned.map(r => r.reason), null]),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW%{customdata}<extra>${name}</extra>`,
      })
    }
    if (expectedAsPlan(d)) {
      const expected = points(d, 'plan', 'forecast_kw', s)
      const texts = cycleTexts(d, rowsOf(d, 'plan').filter(r => r.forecast_kw != null))
      const name = t('timeline.series.expectedNotControlled')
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
      const label = expectedOutlook ? t('timeline.series.expectedOutlookHover') : t('timeline.series.outlookHover')
      out.push({
        name: expectedOutlook ? t('timeline.series.expectedOutlook') : t('timeline.series.outlook'), ...barStyle('outlook', color), ...stepBars(outlook),
        hovertemplate: `${hoverX('dayDateTime')}  %{y:.2f} kW<extra>${label}</extra>`,
      })
    }
    return out
  },
}

// ── on demand: what the plan wanted in the past, next to what was measured ──
export const intended: SeriesDescriptor = {
  key: 'intended',
  get label() { return t('timeline.layer.intended') },
  axis: 'kw',
  defaultOn: () => false,
  available: d => !isLong(d) && has(d, 'intended_kw'),
  build(d, ctx) {
    const s = seg(d, 'past')!
    const line = steps(s.rows.map(r => ({ t: r.t, ms: rowMs(s, r),
      y: r.intended_kw == null ? null : sign(ctx) * r.intended_kw })))
    // A thin dark line over the measured power: where they part, the device did not follow.
    return [{
      name: t('timeline.series.plannedThen'), mode: 'lines', ...line, ...lineStyle('intended', ctx.colors.neutral, 1.4),
      hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>${t('timeline.series.plannedThenHover')}</extra>`,
    }]
  },
}

/** The names of a charge level's lines: measured, planned, outlook. */
export interface LevelNames { name: string, planned: string, outlook: string }

/** A battery's state of charge, by its lines. */
export const socNames = (): LevelNames => ({
  name: t('timeline.soc.name'), planned: t('timeline.soc.planned'), outlook: t('timeline.soc.outlook'),
})
/** A car's charge level, by its lines. */
export const carSocNames = (): LevelNames => ({
  name: t('timeline.carSoc.name'), planned: t('timeline.carSoc.planned'), outlook: t('timeline.carSoc.outlook'),
})

/** Where the planned line of a car that is away picks up: its expected
 *  arrival (time and charge level). */
export interface SocJoin { t: string, y: number }

/** A state of charge (%): measured, then planned (each level at the end of
 *  its step, the line starting at the last measured one), then the outlook.
 *  With *join* (a car that is away), the planned line runs from the last
 *  measured level down to the expected arrival level at the expected
 *  plug-in, then on with the plan. */
/** The level at the end of each step, with a break (null) where steps are
 *  missing in between: a car that is away has no level, so its line has a gap
 *  there instead of a bridge. */
function levelsWithGaps(pts: { t: string, ms: number, y: number }[]): { x: (string)[], y: (number | null)[] } {
  const x: string[] = [], y: (number | null)[] = []
  pts.forEach((p, i) => {
    const prev = pts[i - 1]
    if (prev && new Date(p.t).getTime() > new Date(prev.t).getTime() + prev.ms) { x.push(plotTime(p.t)); y.push(null) }
    x.push(atEnd(p)); y.push(p.y)
  })
  return { x, y }
}

export function socTraces(d: TimelineData, col: Column, color: string, names: LevelNames, join?: SocJoin): Trace[] {
  const { name } = names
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
    const { x, y } = levelsWithGaps(planned)
    const joinMs = join ? new Date(join.t).getTime() : NaN
    if (join && last && joinMs > new Date(last.t).getTime() && joinMs <= new Date(planned[0].t).getTime() + planned[0].ms) {
      // Away: from the last measured level now to the arrival level at the plug-in.
      x.unshift(plotTime(last.t), plotTime(join.t)); y.unshift(last.y, join.y)
    }
    else if (last) { x.unshift(plotTime(planned[0].t)); y.unshift(last.y) }
    out.push({ name: names.planned, mode: 'lines', x, y, ...line('plan'),
      hovertemplate: `%{x|${when(d)}}  %{y:.0f} %<extra>${names.planned}</extra>` })
  }
  const ahead = points(d, 'outlook', col)
  if (ahead.length) {
    const { x, y } = levelsWithGaps(ahead)
    const lastPlanned = planned.at(-1)
    if (lastPlanned) { x.unshift(atEnd(lastPlanned)); y.unshift(lastPlanned.y) }
    out.push({ name: names.outlook, mode: 'lines', x, y, ...line('outlook'),
      hovertemplate: `${hoverX('dayDateTime')}  %{y:.0f} %<extra>${names.outlook}</extra>` })
  }
  return out
}

// ── battery: state of charge ──
export const soc: SeriesDescriptor = {
  key: 'soc',
  get label() { return t('timeline.layer.soc') },
  axis: 'pct',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'soc_pct'),
  build: (d, ctx) => socTraces(d, 'soc_pct', ctx.colors.soc, socNames()),
}

// ── a charger or a car: the car's charge level and the targets of its charge plan ──
const TARGET_SOURCE: Record<string, () => string> = {
  weekly: () => t('timeline.target.weekly'), override: () => t('timeline.target.override'),
}

/** Markers for every target of the car's charge plan in the visible range,
 *  apart from the charge level line: diamonds in the car's colour, filled
 *  for a day override and open for a weekly target; with a target above the
 *  charge limit, the limit as a faint dotted line (the part above it is
 *  charged just before the target is due). */
export function carTargetTraces(d: TimelineData, ctx: SeriesContext): Trace[] {
  const lo = new Date(d.start).getTime()
  const hi = new Date(d.end).getTime()
  const inView = (d.car_targets ?? []).filter((target) => {
    const at = new Date(target.by).getTime()
    return at >= lo && at <= hi
  })
  if (!inView.length) return []
  const limit = d.car_charge_limit_pct
  const above = limit != null && inView.some(target => target.soc_pct > limit + 0.05)
  const out: Trace[] = []
  const label = (target: { soc_pct: number, source: string }) => {
    const name = TARGET_SOURCE[target.source]?.() ?? t('timeline.target.other')
    return above && limit != null && target.soc_pct > limit + 0.05
      ? t('timeline.target.aboveLimit', { name, limit: fmt(limit, 0) })
      : name
  }
  const hover = `${hoverX('dayDateTime')}  %{y:.0f} %<extra>%{customdata}</extra>`
  const color = ctx.color ?? ctx.colors.car
  if (above && limit != null) {
    out.push({ name: t('timeline.target.chargeLimit'), mode: 'lines', x: [plotTime(d.start), plotTime(d.end)], y: [limit, limit],
      line: { color: withAlpha(ctx.colors.neutral, 0.7), width: 1, dash: 'dot' },
      hovertemplate: `${t('timeline.target.chargeLimitAt', { limit: fmt(limit, 0) })}<extra></extra>` })
  }
  // A day override and a journey's target each get their own marker; every
  // other target (the weekly plan, a day type's) is a weekly target.
  const own = ['override', 'journey']
  for (const source of ['weekly', ...own]) {
    const mine = inView.filter(target => (own.includes(target.source) ? target.source : 'weekly') === source)
    if (!mine.length) continue
    const name = source === 'override'
      ? t('timeline.target.override')
      : source === 'journey' ? t('timeline.target.journey') : t('timeline.target.weekly')
    const symbol = source === 'override' ? 'diamond' : source === 'journey' ? 'star' : 'diamond-open'
    out.push({ name, mode: 'markers', x: mine.map(target => plotTime(target.by)), y: mine.map(target => target.soc_pct),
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
  const how = e.probability != null
    ? t('timeline.arrival.likely', { pct: fmt(Math.round(e.probability * 100), 0) })
    : t('timeline.arrival.assumed')
  return [{ name: t('timeline.arrival.name'), mode: 'markers', x: [plotTime(e.from)], y: [e.soc_pct],
    customdata: [t('timeline.arrival.hover', { how })],
    marker: { symbol: 'circle-open', size: 11, color: ctx.color ?? ctx.colors.car, line: { width: 2, color: ctx.color ?? ctx.colors.car } },
    hovertemplate: `${hoverX('dayTime')}  %{y:.0f} %<extra>%{customdata}</extra>` }]
}

export const carSoc: SeriesDescriptor = {
  key: 'car_soc',
  get label() { return t('timeline.layer.carSoc') },
  axis: 'pct',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'car_soc_pct'),
  build(d, ctx) {
    const e = d.expected
    const join = e?.from && e.soc_pct != null ? { t: e.from, y: e.soc_pct } : undefined
    return [...socTraces(d, 'car_soc_pct', ctx.colors.soc, carSocNames(), join), ...carTargetTraces(d, ctx),
      ...expectedArrivalTraces(d, ctx)]
  },
}

// ── a load kept between two thresholds: its value (temperature) and band ──
export const temperature: SeriesDescriptor = {
  key: 'value',
  get label() { return t('timeline.layer.temperature') },
  axis: 'value',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'value'),
  build(d, ctx) {
    const temp = d.band?.unit === '°C'
    const name = temp ? t('timeline.value.temperature') : t('timeline.value.value')
    const unit = shownUnit(d.band?.unit)
    const shown = (y: number | null) => toShownIn(d.band?.unit, y)
    const color = ctx.colors.soc
    const out: Trace[] = []
    const measured = points(d, 'past', 'value')
    if (measured.length) {
      out.push({ name, mode: 'lines', x: measured.map(p => plotTime(p.t)), y: measured.map(p => shown(p.y)),
        line: { color, width: 2 }, hovertemplate: `%{x|${when(d)}}  %{y:.1f} ${unit}<extra>${name}</extra>` })
    }
    const planned = points(d, 'plan', 'value')
    if (planned.length) {
      out.push({ name: temp ? t('timeline.value.expectedTemperature') : t('timeline.value.expectedValue'), mode: 'lines',
        x: planned.map(p => plotTime(p.t)), y: planned.map(p => shown(p.y)), line: { color: withAlpha(color, TINT.plan), width: 2 },
        hovertemplate: `%{x|${when(d)}}  %{y:.1f} ${unit}<extra>${t('timeline.value.expected')}</extra>` })
    }
    return out
  },
}

// ── a PV system: what the solar forecast expected ──
export const pvForecast: SeriesDescriptor = {
  key: 'pv_forecast',
  get label() { return t('timeline.layer.pvForecast') },
  axis: 'kw',
  defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'pv_forecast_kw'),
  build(d, ctx) {
    const color = ctx.color ?? ctx.colors.solar
    const out: Trace[] = []
    const past = seg(d, 'past')
    if (past && past.rows.some(r => r.pv_forecast_kw != null)) {
      // Next to what was produced: a thin dark line of what the day before expected.
      out.push({ name: t('timeline.series.forecastThen'), mode: 'lines',
        ...steps(past.rows.map(r => ({ t: r.t, ms: rowMs(past, r), y: r.pv_forecast_kw ?? null }))),
        ...lineStyle('intended', ctx.colors.neutral, 1.4),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>${t('timeline.series.forecastThenHover')}</extra>` })
    }
    const plan = points(d, 'plan', 'pv_forecast_kw')
    if (plan.length) {
      // Ahead the forecast is what the plan counts on: drawn as the plan.
      const name = t('timeline.series.solarForecast')
      out.push({ name, ...powerTrace(d, 'plan', color, plan),
        hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW<extra>${name}</extra>` })
    }
    const outlook = points(d, 'outlook', 'pv_forecast_kw')
    if (outlook.length) {
      out.push({ name: t('timeline.series.solarOutlook'), ...barStyle('outlook', color), ...stepBars(outlook),
        hovertemplate: `${hoverX('dayDateTime')}  %{y:.2f} kW<extra>${t('timeline.series.solarOutlookHover')}</extra>` })
    }
    return out
  },
}

// ── a load: the consumption it is expected to have (its learned forecast) ──
export const forecast: SeriesDescriptor = {
  key: 'forecast',
  get label() { return t('timeline.layer.forecast') },
  axis: 'kw',
  defaultOn: () => false,
  available: d => !isLong(d) && has(d, 'forecast_kw') && !expectedAsPlan(d),
  build(d, ctx) {
    // A line in the plan's tint over the plan and the outlook, without fill:
    // it is what the plan expects, not what it controls.
    const pts = [...points(d, 'plan', 'forecast_kw'), ...points(d, 'outlook', 'forecast_kw')]
    if (!pts.length) return []
    const texts = cycleTexts(d, rowsOf(d, 'plan').filter(r => r.forecast_kw != null))
    const name = t('timeline.series.expectedConsumption')
    return [{ name, mode: 'lines', ...steps(pts), ...lineStyle('plan', powerColor(ctx), 1.6),
      customdata: [...texts, ...Array(pts.length - texts.length + 1).fill('')],
      hovertemplate: `%{x|${when(d)}}  %{y:.2f} kW%{customdata}<extra>${name}</extra>` }]
  },
}
