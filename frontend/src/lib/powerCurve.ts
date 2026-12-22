// The "Power by SoC" card of the Learning tab (a power_curve entry of
// /api/learned): what it says and draws per direction.
import type { PlotTrace } from './plotly'
import { t } from '../i18n'
import { fmt, fmtKw } from './format'

export interface PowerCurveBin {
  soc_pct: number
  /** The learned limit; null where nothing is learned (the reference applies). */
  limit_kw: number | null
  learned: boolean
  limited_minutes: number
  followed_minutes: number
}

export interface PowerCurveDirection {
  direction: 'charge' | 'discharge'
  rated_kw: number
  /** The reference line: the configured limit (a car without one: the highest charger's). */
  reference_kw?: number
  /** 'configured' (battery), 'car' or 'charger' (a car without its own limit). */
  reference_source?: string
  tapers: boolean
  learned_any?: boolean
  bins: PowerCurveBin[]
}

export interface PowerCurveColors {
  model: string
  configured: string
  limited: string
}

const kw = (v: number) => fmtKw(v)

/** Learned limits closer together than this are one flat limit. */
const FLAT_KW = 0.2

export function referenceKw(d: PowerCurveDirection): number {
  return d.reference_kw ?? d.rated_kw
}

/** Bins with a learned limit. */
export function learnedBins(d: PowerCurveDirection): PowerCurveBin[] {
  return d.bins.filter(b => b.learned && b.limit_kw != null)
}

/** Name of the reference line. */
export function referenceName(d: PowerCurveDirection, deviceKind: string): string {
  if (deviceKind !== 'vehicle') return t('learning.powerCurve.reference.max')
  return d.reference_source === 'charger' ? t('learning.powerCurve.reference.charger') : t('learning.powerCurve.reference.car')
}

/** The card's value: what was learned. */
export function curveHeadline(d: PowerCurveDirection, deviceKind: string): string {
  const learned = learnedBins(d)
  if (!learned.length) return t('learning.powerCurve.nothingLearned')
  if (deviceKind === 'vehicle') {
    // A car's flat limit below its own (10.4 kW at 11 kW) is no slowing down.
    const vals = learned.map(b => b.limit_kw as number)
    return Math.max(...vals) - Math.min(...vals) < FLAT_KW ? t('learning.powerCurve.belowLimit') : t('learning.powerCurve.slowsDown')
  }
  return d.tapers ? t('learning.powerCurve.slowsDown') : t('learning.powerCurve.fullPower')
}

/** The card's line under the value: reference, and the learned limits. */
export function curveSubline(d: PowerCurveDirection, deviceKind: string): string {
  const ref = referenceKw(d)
  const refText = deviceKind === 'vehicle'
    ? (d.reference_source === 'charger' ? t('learning.powerCurve.sub.charger', { power: kw(ref) }) : t('learning.powerCurve.sub.car', { power: kw(ref) }))
    : t('learning.powerCurve.sub.max', { power: kw(ref) })
  const learned = learnedBins(d)
  if (!learned.length) return t('learning.powerCurve.sub.nothingLearned', { reference: refText })
  const vals = learned.map(b => b.limit_kw as number)
  const lo = Math.min(...vals)
  const hi = Math.max(...vals)
  const range = hi - lo < 0.05 ? kw(hi) : `${fmt(lo, 1)}–${kw(hi)}`
  return t('learning.powerCurve.sub.learned', { reference: refText, range })
}

/** Where the learned limits are (the card's footnote line). */
export function curveWhere(d: PowerCurveDirection): string {
  const learned = learnedBins(d)
  if (!learned.length) {
    return t('learning.powerCurve.whereNothing')
  }
  const first = learned[0]
  const last = learned[learned.length - 1]
  return t('learning.powerCurve.where', { from: first.soc_pct - 2.5, to: last.soc_pct + 2.5 })
}

/** Plotly traces: minutes limited (bars), the reference line, and the
 * learned limits (only where learned: the line breaks elsewhere). */
export function curveTraces(d: PowerCurveDirection, deviceKind: string, C: PowerCurveColors): PlotTrace[] {
  const ref = referenceKw(d)
  const traces: PlotTrace[] = [
    { type: 'bar', name: t('learning.powerCurve.chart.limited'), x: d.bins.map(b => b.soc_pct),
      y: d.bins.map(b => b.limited_minutes), yaxis: 'y2', marker: { color: C.limited },
      hovertemplate: `${t('learning.powerCurve.chart.limitedHover', { minutes: '%{y}', soc: '%{x}' })}<extra></extra>` },
    { type: 'scatter', mode: 'lines', name: referenceName(d, deviceKind), x: [0, 100], y: [ref, ref],
      line: { color: C.configured, dash: 'dot' }, hoverinfo: 'skip' },
  ]
  if (learnedBins(d).length) {
    traces.push({
      type: 'scatter', mode: 'lines+markers', name: t('learning.powerCurve.chart.learned'), x: d.bins.map(b => b.soc_pct),
      y: d.bins.map(b => (b.learned ? b.limit_kw : null)), connectgaps: false,
      line: { color: C.model, shape: 'linear' }, marker: { size: 6 },
      hovertemplate: `${t('learning.powerCurve.chart.learnedHover', { power: '%{y:.2f} kW', soc: '%{x}' })}<extra></extra>`,
    })
  }
  return traces
}
