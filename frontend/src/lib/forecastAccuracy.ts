// How well the forecasts the planner used worked (/api/forecast/accuracy):
// per hour what happened and what was forecast some days ahead, per
// metric, for the Learnings page.  The forecast is drawn like the plan on
// the standard timeline: the colour of the thing, a lighter tint; what
// happened in full colour.
import { withAlpha } from './chartTheme'
import { t } from '../i18n'
import { fmt } from './format'
import { fmtPricePerKwh, priceScale } from './money'
import { hoverX, plotTime } from './plotTime'
import { TINT } from './timeline/series'

export type Metric = 'price' | 'solar' | 'load'

/** Where the learned price forecast estimated the price: the range 8 of 10
 *  prices were expected in, per hour, and how many hours landed in it. */
export interface PriceRange {
  low: (number | null)[]
  high: (number | null)[]
  inside: number
  hours: number
}

export interface MetricData {
  actual: (number | null)[]
  forecast: Record<string, (number | null)[]>
  deviation: Record<string, { value: number | null; days: number }>
  /** Prices only: per lead, null where no price was estimated with a range. */
  range?: Record<string, PriceRange | null>
}

export interface AccuracyData {
  start: string
  end: string
  days: number
  t: string[]
  leads: number[]
  price: MetricData
  solar: MetricData
  load: MetricData
}

export const METRICS: Metric[] = ['price', 'solar', 'load']

/** Days ahead a forecast was made, as the lead switch says it. */
export function leadLabel(lead: number): string {
  if (lead === 0) return t('learning.accuracy.lead.sameDay')
  return t('learning.accuracy.lead.daysAhead', { n: lead }, lead)
}

/** A forecast's name in a chart. */
export function forecastName(lead: number): string {
  return lead === 0 ? t('learning.accuracy.forecastSameDay') : t('learning.accuracy.forecastDaysAhead', { n: lead }, lead)
}

/** The lead to show: *wanted* when recorded, else 1 day ahead, else the first. */
export function pickLead(leads: number[], wanted: number | null | undefined): number | null {
  if (!leads.length) return null
  if (wanted != null && leads.includes(wanted)) return wanted
  return leads.includes(1) ? 1 : leads[0]
}

/** Prices come per kWh and are shown in the price unit (ct/kWh); energy in kWh. */
const scale = (m: Metric) => (m === 'price' ? priceScale().factor : 1)
/** The unit of a metric's axis: "ct/kWh", "kWh". */
export const unitOf = (m: Metric): string => (m === 'price' ? priceScale().perKwh : 'kWh')

/** The one figure of a lead: how far off it was on average. */
export function deviationText(data: AccuracyData | null, metric: Metric, lead: number | null): string {
  const d = lead == null ? undefined : data?.[metric]?.deviation?.[String(lead)]
  if (!d || d.value == null || !d.days) return t('learning.accuracy.notEnough')
  return metric === 'price'
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
    ? `Off by ${fmtPricePerKwh(d.value)} on average · ${days}`
    : `Off by ${fmt(d.value, 1)} kWh per day on average · ${days}`
=======
    ? t('learning.accuracy.offPrice', { value: fmt(d.value * 100, 1), n: d.days }, d.days)
    : t('learning.accuracy.offEnergy', { value: fmt(d.value, 1), n: d.days }, d.days)
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
}

/** How often the price landed in the range it was expected in (empty without a range). */
export function rangeText(data: AccuracyData | null, lead: number | null): string {
  const r = lead == null ? null : data?.price?.range?.[String(lead)]
  if (!r || !r.hours) return ''
  return t('learning.accuracy.insideRange', { share: Math.round((r.inside / r.hours) * 100) })
}

/** The hours the price landed outside the range it was expected in. */
export function outsideHours(data: AccuracyData | null, lead: number | null): number[] {
  const r = lead == null ? null : data?.price?.range?.[String(lead)]
  if (!data || !r) return []
  const out: number[] = []
  data.price.actual.forEach((a, k) => {
    const lo = r.low[k]
    const hi = r.high[k]
    if (a != null && lo != null && hi != null && (a < lo - 1e-9 || a > hi + 1e-9)) out.push(k)
  })
  return out
}

export interface TraceColors { price: string; solar: string; load: string }

/** The price line is red already: an hour outside the range is a darker red cross. */
export const MISS_COLOR = '#9b1c1c'

const HOUR_MS = 3_600_000
/** The end of an hour, for the chart (local wall clock, as plotTime). */
const hourEnd = (iso: string) => plotTime(new Date(new Date(iso).getTime() + HOUR_MS).toISOString())

/** The chart of *metric*: what happened and the forecast made *lead* days
 *  ahead, per hour; for prices also the range the learned price forecast
 *  expected 8 of 10 prices in, and the hours outside it. */
export function accuracyTraces(
  data: AccuracyData | null, metric: Metric, lead: number | null, colors: TraceColors,
): Record<string, unknown>[] {
  const m = data?.[metric]
  if (!data || !m || !data.t.length) return []
  const x = data.t.map(plotTime)
  const k = scale(metric)
  const y = (vs: (number | null)[] | undefined) => (vs ?? []).map(v => (v == null ? null : v * k))
  const color = colors[metric]
  const digits = metric === 'price' ? priceScale().short : 2
  const hover = (name: string) => `${hoverX('dayDateTime')}  %{y:.${digits}f} ${unitOf(metric)}<extra>${name}</extra>`
  const out: Record<string, unknown>[] = []
  const range = metric === 'price' && lead != null ? m.range?.[String(lead)] : null
  if (range) {
    // Shaded per hour, one closed shape per run of hours with a range (fill
    // 'toself' closes each segment between nulls; 'tonexty' would bridge the
    // hours whose price was published).
    const px: (string | null)[] = []
    const py: (number | null)[] = []
    let run: number[] = []
    const close = () => {
      if (!run.length) return
      for (const i of run) px.push(x[i], hourEnd(data.t[i])), py.push(range.low[i]! * k, range.low[i]! * k)
      for (const i of [...run].reverse()) px.push(hourEnd(data.t[i]), x[i]), py.push(range.high[i]! * k, range.high[i]! * k)
      px.push(null), py.push(null)
      run = []
    }
    data.t.forEach((_, i) => (range.low[i] != null && range.high[i] != null ? run.push(i) : close()))
    close()
    out.push({
      name: t('learning.accuracy.chart.range'), mode: 'lines', x: px, y: py, connectgaps: false,
      line: { width: 0 }, fill: 'toself', fillcolor: withAlpha(color, 0.16), hoverinfo: 'skip',
    })
  }
  if (lead != null) {
    const name = forecastName(lead)
    out.push({
      name, mode: 'lines', x, y: y(m.forecast[String(lead)]), connectgaps: false,
      line: { color: withAlpha(color, TINT.plan), width: 2, dash: 'dot', shape: 'hv' }, hovertemplate: hover(name),
    })
  }
  const real = metric === 'price' ? t('learning.accuracy.chart.priceApplied') : t('learning.accuracy.chart.measured')
  out.push({
    name: real, mode: 'lines', x, y: y(m.actual), connectgaps: false,
    line: { color, width: 1.8, shape: 'hv' }, hovertemplate: hover(real),
  })
  const missed = metric === 'price' ? outsideHours(data, lead) : []
  if (missed.length) {
    const outside = t('learning.accuracy.chart.outside')
    // A cross in the middle of each hour the price left its range.
    const mid = (i: number) => plotTime(new Date(new Date(data.t[i]).getTime() + HOUR_MS / 2).toISOString())
    out.push({
      name: outside, mode: 'markers', x: missed.map(mid), y: missed.map(i => (m.actual[i] ?? 0) * k),
      marker: { symbol: 'x-thin', size: 7, color: MISS_COLOR, line: { width: 2, color: MISS_COLOR } },
      hovertemplate: hover(outside),
    })
  }
  return out
}

/** Solar and consumption per local day: the forecast's and the measured
 *  total of every day that is complete on both sides (else no bar). */
export function dailyTraces(
  data: AccuracyData | null, metric: Metric, lead: number | null, colors: TraceColors,
): Record<string, unknown>[] {
  const m = data?.[metric]
  if (!data || !m || !data.t.length || lead == null) return []
  const fc = m.forecast[String(lead)] ?? []
  const days = new Map<string, number[]>()
  data.t.forEach((at, k) => {
    const day = plotTime(at).slice(0, 10)
    days.set(day, [...(days.get(day) ?? []), k])
  })
  const x: string[] = []
  const f: (number | null)[] = []
  const a: (number | null)[] = []
  for (const [day, ks] of days) {
    // A whole day: 23 to 25 hours with the change of daylight saving.
    const whole = ks.length >= 23 && plotTime(data.t[ks[ks.length - 1]]).slice(11, 13) === '23'
    const sum = (vs: (number | null)[]) =>
      whole && ks.every(i => vs[i] != null) ? ks.reduce((sum, i) => sum + (vs[i] as number), 0) : null
    x.push(day)
    f.push(sum(fc))
    a.push(sum(m.actual))
  }
  const color = colors[metric]
  const name = forecastName(lead)
  const real = t('learning.accuracy.chart.measured')
  const hover = (n: string) => `${hoverX('dayDate')}  %{y:.1f} kWh<extra>${n}</extra>`
  return [
    { type: 'bar', name, x, y: f, marker: { color: withAlpha(color, TINT.plan) }, hovertemplate: hover(name) },
    { type: 'bar', name: real, x, y: a, marker: { color }, hovertemplate: hover(real) },
  ]
}
