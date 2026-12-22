// The forecast chart of the learned PV model.
import { t } from '../../i18n'
import { hoverX, plotFormat, plotHour } from '../plotTime'
import type { FitColours } from './colours'
import type { PvForecastPoint, Trace } from './types'

/** A correction by the last hour smaller than this (kW) is not drawn. */
const CORRECTION_KW = 0.01

export const PV_FORECAST_LAYOUT = () => ({
  xaxis: { type: 'date', tickformat: plotFormat('hour') }, yaxis: { title: 'kW', rangemode: 'tozero' },
  yaxis2: { overlaying: 'y', side: 'right', range: [0, 100], showgrid: false, title: t('learning.pv.chart.cloudAxis') },
  legend: { orientation: 'h', y: -0.2 },
})

/** Cloud cover as bars, the forecast as a stepped line, and the model before
 *  the correction by the last hour where the two differ. */
export function pvForecastTraces(points: PvForecastPoint[], C: FitColours): Trace[] {
  if (!points.length) return []
  const x = points.map(p => plotHour(p.t))
  const cloud = t('learning.pv.chart.cloudCover')
  const forecast = t('learning.pv.chart.forecast')
  const before = t('learning.pv.chart.beforeCorrection')
  const traces: Trace[] = [
    {
      name: cloud, type: 'bar', yaxis: 'y2', marker: { color: 'rgba(141,152,145,.18)' },
      x, y: points.map(p => p.cloud), hovertemplate: `${hoverX('dayTime')} · %{y:.0f} %<extra>${cloud}</extra>`,
    },
    {
      name: forecast, type: 'scatter', mode: 'lines', line: { color: C.model, width: 2, shape: 'hv' },
      x, y: points.map(p => p.kw), hovertemplate: `${hoverX('dayTime')} · %{y:.2f} kW<extra>${forecast}</extra>`,
    },
  ]
  if (points.some(p => Math.abs(p.kw - p.model_kw) > CORRECTION_KW)) {
    traces.push({
      name: before, type: 'scatter', mode: 'lines',
      line: { color: C.model, width: 1.5, dash: 'dot', shape: 'hv' },
      x, y: points.map(p => p.model_kw), hovertemplate: `${hoverX('dayTime')} · %{y:.2f} kW<extra>${before}</extra>`,
    })
  }
  return traces
}
