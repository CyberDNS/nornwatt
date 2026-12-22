// The price lane: paid, day-ahead and estimated prices, and the range of an estimate.
import type { PriceEstimate, PriceSource, Row, SeriesDescriptor, TimelineData } from '../types'
import { withAlpha } from '../../chartTheme'
import { fmt } from '../../format'
import { plotTime } from '../../plotTime'
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
import { fmtPricePerKwh, priceHover, priceScale, priceValue } from '../../money'
=======
import { t } from '../../../i18n'
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
import { PRICE_LOOK, TINT, has, isLong, rowMs, when } from './primitives'

const PRICE_NAME: Record<PriceSource, () => string> = {
  actual: () => t('timeline.price.paid'),
  day_ahead: () => t('timeline.price.dayAhead'),
  estimated: () => t('timeline.price.estimated'),
}

// ── the price: why something happens when it does ──
export const price: SeriesDescriptor = {
  key: 'price',
  get label() { return t('timeline.layer.price') },
  axis: 'price',
  defaultOn: d => d.tariff.variable,
  available: d => !isLong(d) && has(d, 'price'),
  build(d, ctx) {
    const color = ctx.colors.import
    const named = (source: PriceSource) => (d.tariff.label
      ? t('timeline.price.ofTariff', { price: PRICE_NAME[source](), tariff: d.tariff.label })
      : PRICE_NAME[source]())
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
        l.y.push(priceValue(r.price), priceValue(r.price))
        const range = priceRangeText(r)
        l.range.push(range, range)
        l.end = to
      }
    }
    return (Object.keys(lines) as PriceSource[]).filter(k => lines[k].x.length).map(k => ({
      name: PRICE_NAME[k](), mode: 'lines', x: lines[k].x, y: lines[k].y,
      // Estimated: dotted, so it reads apart from the published price.
      line: { color: withAlpha(color, TINT[PRICE_LOOK[k]]), width: 1.6, ...(k === 'estimated' ? { dash: 'dot' } : {}) },
      // An estimate with a range names both its edges.
      ...(k === 'estimated' && lines[k].range.some(Boolean) ? { customdata: lines[k].range } : {}),
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
      hovertemplate: `%{x|${when(d)}}  ${priceHover()}${k === 'estimated' && lines[k].range.some(Boolean) ? '%{customdata}' : ''}`
        + `<extra>${PRICE_NAME[k]}${tariff}</extra>`,
=======
      hovertemplate: `%{x|${when(d)}}  %{y:.1f} ct/kWh${k === 'estimated' && lines[k].range.some(Boolean) ? '%{customdata}' : ''}`
        + `<extra>${named(k)}</extra>`,
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
    }))
  },
}

/** Whether a row carries the range of a learned price estimate. */
const ranged = (r: Row) => r.price_low != null && r.price_high != null

/** A price's range for its tooltip: "<br>range 54.5–65.4 ct/kWh" (empty without one). */
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
export const priceRangeText = (r: Row) =>
  ranged(r) ? `<br>range ${fmt(priceValue(r.price_low!), priceScale().short)}–${fmtPricePerKwh(r.price_high!)}` : ''
=======
export const priceRangeText = (r: Row) => (ranged(r)
  ? '<br>' + t('timeline.price.range', { low: fmt(r.price_low! * 100, 1), high: fmt(r.price_high! * 100, 1) })
  : '')
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe

/** The range 8 of 10 real prices landed in, where the learned price
 *  forecast estimated the price: shaded under the price line, per run of
 *  steps (a gap breaks it). */
export const priceRange: SeriesDescriptor = {
  key: 'price_range',
  get label() { return t('timeline.layer.priceRange') },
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
        run.low.push(priceValue(r.price_low!), priceValue(r.price_low!))
        run.high.push(priceValue(r.price_high!), priceValue(r.price_high!))
        end = to
      }
    }
    const fill = withAlpha(ctx.colors.import, 0.16)
    return runs.flatMap(run => [
      { name: t('timeline.layer.priceRange'), mode: 'lines', x: run.x, y: run.low, line: { width: 0 }, hoverinfo: 'skip' },
      { name: t('timeline.price.rangeName'), mode: 'lines', x: run.x, y: run.high, line: { width: 0 },
        fill: 'tonexty', fillcolor: fill, hoverinfo: 'skip' },
    ])
  },
}

/** How the estimated prices were made, in a sentence (empty without any). */
export const PRICE_ESTIMATE: Record<PriceEstimate, string> = {
  get spot_forecast() { return t('timeline.estimate.spotForecast') },
  get spot_weekly_mean() { return t('timeline.estimate.spotWeeklyMean') },
  get weekly_mean() { return t('timeline.estimate.weeklyMean') },
  get daily_repeat() { return t('timeline.estimate.dailyRepeat') },
}

/** What the timeline says about its estimated prices: how they were made
 *  (empty when no price shown is estimated). */
export function priceEstimateNote(d: TimelineData): string {
  if (isLong(d) || !d.segments.some(s => s.rows.some(r => r.price_source === 'estimated' && r.price != null))) return ''
  const note = d.tariff.estimate ? PRICE_ESTIMATE[d.tariff.estimate] : undefined
  if (!note) return t('timeline.estimate.unknown')
  // The range is only mentioned where it is drawn.
  return d.tariff.estimate === 'spot_forecast' && !priceRange.available(d)
    ? t('timeline.estimate.spotForecastNoRange')
    : note
}
