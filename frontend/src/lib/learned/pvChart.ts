// The forecast chart of the learned PV model.
import { hoverX, plotFormat, plotHour } from '../plotTime'
import type { FitColours } from './colours'
import type { PvForecastPoint, Trace } from './types'

/** A correction by the last hour smaller than this (kW) is not drawn. */
const CORRECTION_KW = 0.01

export const PV_FORECAST_LAYOUT = () => ({
  xaxis: { type: 'date', tickformat: plotFormat('hour') }, yaxis: { title: 'kW', rangemode: 'tozero' },
  yaxis2: { overlaying: 'y', side: 'right', range: [0, 100], showgrid: false, title: 'cloud %' },
  legend: { orientation: 'h', y: -0.2 },
})

/** Cloud cover as bars, the forecast as a stepped line, and the model before
 *  the correction by the last hour where the two differ. */
export function pvForecastTraces(points: PvForecastPoint[], C: FitColours): Trace[] {
  if (!points.length) return []
  const x = points.map(p => plotHour(p.t))
  const traces: Trace[] = [
    {
      name: 'Cloud cover', type: 'bar', yaxis: 'y2', marker: { color: 'rgba(141,152,145,.18)' },
      x, y: points.map(p => p.cloud), hovertemplate: `${hoverX('dayTime')} · %{y:.0f} %<extra>Cloud cover</extra>`,
    },
    {
      name: 'Forecast', type: 'scatter', mode: 'lines', line: { color: C.model, width: 2, shape: 'hv' },
      x, y: points.map(p => p.kw), hovertemplate: `${hoverX('dayTime')} · %{y:.2f} kW<extra>Forecast</extra>`,
    },
  ]
  if (points.some(p => Math.abs(p.kw - p.model_kw) > CORRECTION_KW)) {
    traces.push({
      name: 'Before the correction', type: 'scatter', mode: 'lines',
      line: { color: C.model, width: 1.5, dash: 'dot', shape: 'hv' },
      x, y: points.map(p => p.model_kw), hovertemplate: `${hoverX('dayTime')} · %{y:.2f} kW<extra>Before the correction</extra>`,
    })
  }
  return traces
}
