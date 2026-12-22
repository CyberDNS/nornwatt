// A group of devices: the Combined lane, and which series a category gets.
import type { Look, SegmentKind, SeriesDescriptor, Trace } from '../types'
import { withAlpha } from '../../chartTheme'
import { energyWords } from '../../energy'
import { t } from '../../../i18n'
import { hoverX, plotTime } from '../../plotTime'
import { carSoc, forecast, intended, power, pvForecast, soc, socNames, socTraces, temperature } from './device'
import { price } from './price'
import { HOUR, TINT, barStyle, has, isLong, isMid, rowMs, rowsOf, seg, stepBars, steps, when } from './primitives'

// ── a group: the Combined lane ──

export const KINDS: [SegmentKind, Look][] = [['past', 'measured'], ['plan', 'plan'], ['outlook', 'outlook']]

/** The group's power: the devices stacked in their colours (charging up,
 *  discharging down), each part of time in its tint. */
export const combinedPower: SeriesDescriptor = {
  key: 'power',
  get label() { return t('timeline.layer.power') },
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
      const [into, given] = energyWords(ctx.category)
      for (const p of parts) {
        const y = days.map(r => r.parts?.[p.id] ?? 0)
        if (y.some(v => v)) {
          out.push({ type: 'bar', name: p.label, x, y, marker: { color: p.color },
            hovertemplate: `${hoverX('dayDateYear')}  %{y:.2f} kWh<extra>${t('timeline.partEnergy', { part: p.label, what: into ?? t('timeline.consumed') })}</extra>` })
        }
        const down = days.map(r => -(r.parts_out?.[p.id] ?? 0))
        if (given && down.some(v => v)) {
          out.push({ type: 'bar', name: p.label, x, y: down, marker: { color: withAlpha(p.color, 0.55) },
            customdata: down.map(v => -v),
            hovertemplate: `${hoverX('dayDateYear')}  %{customdata:.2f} kWh<extra>${t('timeline.partEnergy', { part: p.label, what: given })}</extra>` })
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
  // A getter is not copied by the spread: read the name when shown.
  get label() { return soc.label },
  build: (d, ctx) => socTraces(d, 'soc_pct', ctx.colors.soc, socNames()),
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
