// The chart of a thermal model: measured against model, with the share of
// each 15 minutes the device ran and the thresholds.
import { t } from '../../i18n'
import { shownUnit, toShownIn } from '../format'
import { hoverX, plotFormat, plotTime } from '../plotTime'
import type { FitColours } from './colours'
import type { Layout, ThermalPoint, Trace } from './types'

/** Points further apart than this have a gap between them (the series is per 15 minutes). */
const GAP_MS = 16 * 60000
const WINDOW_MS = 15 * 60000

/** The running share as bars, measured and model as lines, broken where the
 *  history has a gap, and the ambient input when the series has one. */
export function thermalTraces(series: ThermalPoint[], deviceUnit: string, C: FitColours): Trace[] {
  // Values come in the device's unit; a temperature is shown in the installation's.
  const unit = shownUnit(deviceUnit)
  const shown = (v: number | null | undefined) => toShownIn(deviceUnit, v)
  // Break the lines where history has a gap (missing windows).
  const rows: ThermalPoint[] = []
  let prev: number | null = null
  for (const r of series) {
    const t = new Date(r.t).getTime()
    if (prev != null && t - prev > GAP_MS) {
      rows.push({ t: new Date(prev + 60000).toISOString(), value: null, model: null, on: {}, ambient: null })
    }
    rows.push(r)
    prev = t
  }
  if (!rows.length) return []
  const x = rows.map(r => plotTime(r.t))
  const measured = t('learning.thermal.chart.measured')
  const model = t('learning.chart.model')
  const on = rows.map(r => Object.values(r.on ?? {}).reduce((a, b) => a + b, 0))
  const traces: Trace[] = [
    // Each point ends its 15-minute window: draw the bar over that window.
    { name: t('learning.thermal.chart.running'), type: 'bar', x, y: on, yaxis: 'y2', marker: { color: C.running },
      width: WINDOW_MS, offset: -WINDOW_MS,
      hovertemplate: `${hoverX('dateTime')} · ${t('learning.thermal.chart.ranShare', { share: '%{y:.0%}' })}<extra></extra>` },
    { name: measured, type: 'scatter', mode: 'lines', x, y: rows.map(r => shown(r.value)),
      line: { color: C.actual, width: 2, shape: 'hv' },
      hovertemplate: `${hoverX('dateTime')} · %{y:.2f} ` + unit + `<extra>${measured}</extra>` },
    { name: model, type: 'scatter', mode: 'lines', x, y: rows.map(r => shown(r.model)),
      line: { color: C.model, width: 2, dash: 'dot' },
      hovertemplate: `${hoverX('dateTime')} · %{y:.2f} ` + unit + `<extra>${model}</extra>` },
  ]
  if (rows.some(r => r.ambient != null)) {
    const ambient = t('learning.thermal.chart.ambient')
    traces.push({ name: ambient, type: 'scatter', mode: 'lines', x, y: rows.map(r => shown(r.ambient)),
      line: { color: C.ambient, width: 1.5 },
      hovertemplate: `${hoverX('dateTime')} · %{y:.2f} ` + unit + `<extra>${ambient}</extra>` })
  }
  return traces
}

/** The value axis in the device's unit, the running share on a hidden axis
 *  (bars up to a quarter of the height), and both thresholds as dashed lines. */
export function thermalLayout(
  item: { unit?: string, bottom_threshold: number, top_threshold: number }, C: FitColours,
): Layout {
  const line = (value: number) => {
    const y = toShownIn(item.unit, value)
    return { type: 'line', xref: 'paper', x0: 0, x1: 1, y0: y, y1: y,
             line: { color: C.limit, width: 1, dash: 'dash' } }
  }
  return {
    xaxis: { type: 'date', tickformat: plotFormat('dateTime') },
    yaxis: { title: shownUnit(item.unit) || t('learning.thermal.chart.valueAxis') },
    yaxis2: { overlaying: 'y', side: 'right', range: [0, 4], showgrid: false, showticklabels: false },
    shapes: [line(item.bottom_threshold), line(item.top_threshold)],
    barmode: 'overlay', bargap: 0,
  }
}
