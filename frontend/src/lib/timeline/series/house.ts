// The whole house (/api/timeline/house): the Home page and the plan page.
import type { Row, SeriesDescriptor, TimelineData, Trace } from '../types'
import { withAlpha } from '../../chartTheme'
import { fmtPrice, priceHover, priceValue } from '../../money'
import { plotFormat, plotTime } from '../../plotTime'
import { t } from '../../../i18n'
import { socNames, socTraces } from './device'
import { KINDS } from './group'
import { price } from './price'
import { TINT, barStyle, has, isLong, isMid, lineStyle, rowMs, seg, stepBars, steps, when } from './primitives'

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
export const col = (kw: string, kwh: string, f = 1) => (r: Row, long: boolean) => {
  const v = num(r[long ? kwh : kw])
  return v == null ? null : f * v
}
const pos = (v: number | null) => (v == null ? null : Math.max(v, 0))
const neg = (v: number | null) => (v == null ? null : Math.min(v, 0))

export const housePart = {
  household: (c: Record<string, string>): HousePart => ({ key: 'household', label: t('timeline.house.household'), color: c.home, value: col('household_kw', 'household_kwh') }),
  heating: (c: Record<string, string>): HousePart => ({ key: 'heating', label: t('timeline.house.heating'), color: c.heating, value: col('heating_cooling_kw', 'heating_cooling_kwh') }),
  cars: (c: Record<string, string>): HousePart => ({ key: 'cars', label: t('timeline.house.cars'), color: c.car, value: col('mobility_kw', 'mobility_kwh') }),
  solar: (c: Record<string, string>): HousePart => ({ key: 'solar', label: t('timeline.house.solar'), color: c.solar, value: col('solar_kw', 'solar_kwh') }),
  charge: (c: Record<string, string>, f = 1): HousePart => ({ key: 'charge', label: t('timeline.house.charge'), color: c.battery,
    value: (r, long) => { const v = long ? num(r.charge_kwh) : pos(num(r.battery_kw)); return v == null ? null : f * v } }),
  discharge: (c: Record<string, string>, f = 1): HousePart => ({ key: 'discharge', label: t('timeline.house.discharge'), color: c.battery,
    value: (r, long) => { const v = long ? num(r.discharge_kwh) : neg(num(r.battery_kw)); return v == null ? null : f * Math.abs(v) } }),
  imported: (c: Record<string, string>, f = 1): HousePart => ({ key: 'import', label: t('timeline.house.import'), color: c.gridImport, value: col('import_kw', 'import_kwh', f) }),
  exported: (c: Record<string, string>, f = 1): HousePart => ({ key: 'export', label: t('timeline.house.export'), color: c.gridExport, value: col('export_kw', 'export_kwh', f) }),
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
  const at = long ? plotFormat('dayDateYear') : when(d)
  for (const [kind, look] of KINDS) {
    const s = seg(d, kind)
    if (!s) continue
    for (const p of parts) {
      // A step without a value (nothing measured yet) is left out, not drawn as zero.
      const pts = s.rows.map(r => ({ t: r.t, ms: rowMs(s, r), y: p.value(r, long) })).filter(q => q.y != null)
      if (!pts.some(q => q.y)) continue
      const tag = kind === 'past'
        ? p.label
        : kind === 'plan' ? t('timeline.house.partPlan', { part: p.label }) : t('timeline.house.partOutlook', { part: p.label })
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
      hovertemplate: `%{x|${long ? plotFormat('dayDateYear') : when(d)}}  %{y:.2f} ${unit}<extra>${p.label}</extra>` })
  }
  return out
}

/** *label*: the layer's name, read when it is shown. */
export const stacked = (key: string, label: () => string, parts: (c: Record<string, string>) => HousePart[]): SeriesDescriptor => ({
  key, get label() { return label() }, axis: 'kw', always: true, defaultOn: () => true,
  available: d => parts({}).some(p => partHasData(d, p)),
  build: (d, ctx) => stackTraces(d, parts(ctx.colors).filter(p => partHasData(d, p)), key),
})

/** The consumption, stacked by what it is for. */
export const houseConsumption = stacked('consumption', () => t('timeline.layer.consumption'), c => [housePart.household(c), housePart.heating(c), housePart.cars(c)])
/** The batteries: charging up, discharging down. */
export const houseBattery = stacked('battery', () => t('timeline.layer.battery'), c => [housePart.charge(c), housePart.discharge(c, -1)])

/** Solar as a line over the consumption: the part under it is what solar covers. */
export const houseSolarLine: SeriesDescriptor = {
  key: 'solar_line', get label() { return t('timeline.house.solar') }, axis: 'kw', always: true, defaultOn: () => true,
  available: d => partHasData(d, housePart.solar({})),
  build: (d, ctx) => partLine(d, housePart.solar(ctx.colors), 2.8),
}

/** The batteries' state of charge (stored / capacity), on the right. */
export const houseSoc: SeriesDescriptor = {
  key: 'soc', get label() { return t('timeline.layer.soc') }, axis: 'pct', always: true, defaultOn: () => true,
  available: d => !isLong(d) && has(d, 'soc_pct'),
  build: (d, ctx) => socTraces(d, 'soc_pct', ctx.colors.soc, socNames()),
}

/** The grid: import up, export down, as lines over the lane; off at first. */
export const houseGrid: SeriesDescriptor = {
  key: 'grid', get label() { return t('timeline.layer.grid') }, axis: 'kw', defaultOn: () => false,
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
  // A getter is not copied by the spread: read the price's name when shown.
  get label() { return price.label },
  build(d, ctx) {
    const out = price.build(d, ctx)
    for (const [i, tariff] of (d.tariffs ?? []).filter(x => !x.default).entries()) {
      const values = d.segments.flatMap(s => s.rows.map(r => r.prices?.[tariff.id]).filter((v): v is number => v != null))
      if (!values.length || fixedPrice(values) != null) continue
      const color = i === 0 ? ctx.colors.importAlt : ctx.colors.neutral
      const x: string[] = []
      const y: (number | null)[] = []
      for (const s of d.segments) {
        for (const r of s.rows) {
          const v = r.prices?.[tariff.id]
          x.push(plotTime(r.t), plotTime(new Date(new Date(r.t).getTime() + rowMs(s, r)).toISOString()))
          y.push(v == null ? null : priceValue(v), v == null ? null : priceValue(v))
        }
      }
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
      out.push({ name: t.label, mode: 'lines', x, y, line: { color, width: 1.4, dash: 'dot' },
        hovertemplate: `%{x|${when(d)}}  ${priceHover()}<extra>${t.label}</extra>` })
=======
      out.push({ name: tariff.label, mode: 'lines', x, y, line: { color, width: 1.4, dash: 'dot' },
        hovertemplate: `%{x|${when(d)}}  %{y:.1f} ct/kWh<extra>${tariff.label}</extra>` })
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
    }
    return out
  },
}

/** What the price strip says besides its lines: the tariffs, a fixed one with its price. */
export function priceNote(d: TimelineData): string {
  const parts = (d.tariffs ?? []).map((tariff) => {
    if (tariff.default) return tariff.label
    const values = d.segments.flatMap(s => s.rows.map(r => r.prices?.[tariff.id]).filter((v): v is number => v != null))
    const fixed = fixedPrice(values)
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
    return fixed != null ? `${t.label} ${fmtPrice(fixed)}, fixed` : `${t.label} (dotted)`
=======
    return fixed != null
      ? t('timeline.tariff.fixed', { tariff: tariff.label, price: fmt(fixed * 100, 2) })
      : t('timeline.tariff.dotted', { tariff: tariff.label })
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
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

export const householdConsumption = stacked('household', () => t('timeline.house.household'), c => [housePart.household(c)])
export const carsPower = stacked('cars', () => t('timeline.house.cars'), c => [housePart.cars(c)])
export const heatingPower = stacked('heating', () => t('timeline.house.heating'), c => [housePart.heating(c)])

export const PLAN_GROUP_LINKS: Record<PlanGroup, string> = { battery: '/batteries', cars: '/cars', heating: '/heating' }

export interface PlanLaneSpec extends HouseLaneSpec { to?: string }

export function planLanes(d: TimelineData, groups: PlanGroup[] = []): PlanLaneSpec[] {
  const has = (g: PlanGroup, s: SeriesDescriptor) => groups.includes(g) || s.available(d)
  const out: PlanLaneSpec[] = [
    { key: 'household', title: t('timeline.lane.householdSolar'), descriptors: [householdConsumption, houseSolarLine, houseGrid], px: [150, 110] },
  ]
  if (has('battery', houseBattery)) {
    out.push({ key: 'battery', title: t('timeline.lane.batteries'), to: PLAN_GROUP_LINKS.battery, descriptors: [houseBattery, houseSoc], px: [110, 80] })
  }
  if (has('cars', carsPower)) {
    out.push({ key: 'cars', title: t('timeline.house.cars'), to: PLAN_GROUP_LINKS.cars, descriptors: [carsPower], px: [90, 70] })
  }
  if (has('heating', heatingPower)) {
    out.push({ key: 'heating', title: t('timeline.house.heating'), to: PLAN_GROUP_LINKS.heating, descriptors: [heatingPower], px: [90, 70] })
  }
  return out
}

/** The lanes of the house that have something to show in *d*: the
 *  consumption with solar always, the batteries when there are any. */
export function houseLanes(d: TimelineData): HouseLaneSpec[] {
  const lanes: HouseLaneSpec[] = [
    { key: 'consumption', title: t('timeline.lane.consumptionSolar'), descriptors: [houseConsumption, houseSolarLine, houseGrid], px: [190, 140] },
    { key: 'battery', title: t('timeline.layer.battery'), descriptors: [houseBattery, houseSoc], px: [110, 80] },
  ]
  return lanes.filter((l, i) => i === 0 || l.descriptors.some(s => s.always && s.available(d)))
}
