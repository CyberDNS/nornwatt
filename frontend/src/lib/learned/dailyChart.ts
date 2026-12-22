// Measured against model per day, over the training history (consumption
// forecast and PV).
import type { FitColours } from './colours'
import type { LearnedDay, Trace } from './types'
import { hoverX, plotFormat } from '../plotTime'

/** The ranges of the chart; 0 days: everything. */
export const DAY_RANGES = [
  { days: 30,  label: '30 d' },
  { days: 90,  label: '90 d' },
  { days: 365, label: '1 y' },
  { days: 0,   label: 'All' },
] as const

export type DayRange = typeof DAY_RANGES[number]

export const DAILY_LAYOUT = () => ({
  xaxis: { type: 'date', tickformat: plotFormat('dateShortYear') }, yaxis: { title: 'kWh/day', rangemode: 'tozero' },
})

/** The last *rangeDays* days (0: all): the days trained on as a line, the
 *  model as a line, and the days left out as marks.  Empty traces are dropped. */
export function dailyTraces(allDays: LearnedDay[], rangeDays: number, C: FitColours): Trace[] {
  if (!allDays.length) return []
  const days = rangeDays ? allDays.slice(-rangeDays) : allDays
  const trained = days.filter(d => d.status === 'used' || d.status === 'no_temp' || d.status === 'suspect')
  const mark = (status: string, name: string, marker: Record<string, unknown>) => {
    const rows = days.filter(d => d.status === status)
    return {
      name, type: 'scatter', mode: 'markers', marker,
      x: rows.map(d => d.date), y: rows.map(d => d.kwh),
      hovertemplate: `${hoverX('dateYear')} · %{y:.1f} kWh<extra>` + name + '</extra>',
    }
  }
  const modelled = days.filter(d => d.model_kwh != null)
  return [
    {
      name: 'Actual', type: 'scatter', mode: 'lines', line: { color: C.actual, width: 2 },
      x: trained.map(d => d.date), y: trained.map(d => d.kwh), connectgaps: false,
      hovertemplate: `${hoverX('dateYear')} · %{y:.1f} kWh<extra>Actual</extra>`,
    },
    {
      name: 'Model', type: 'scatter', mode: 'lines', line: { color: C.model, width: 2 },
      x: modelled.map(d => d.date), y: modelled.map(d => d.model_kwh),
      hovertemplate: `${hoverX('dateYear')} · %{y:.1f} kWh<extra>Model</extra>`,
    },
    mark('excluded', 'Excluded', { color: C.excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
    mark('outlier', 'Dropped as outlier', { color: C.outlier, size: 9, symbol: 'diamond-open', line: { width: 2 } }),
    mark('suspect', 'Snow or fog on the panels', { color: C.excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
  ].filter(t => t.x.length)
}
