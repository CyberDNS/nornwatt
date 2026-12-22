// Measured against model per day, over the training history (consumption
// forecast and PV).
import { t } from '../../i18n'
import type { FitColours } from './colours'
import type { LearnedDay, Trace } from './types'
import { hoverX, plotFormat } from '../plotTime'

/** The ranges of the chart; 0 days: everything. */
export const DAY_RANGES = [
  { days: 30,  get label() { return t('common.duration.days', { n: 30 }) } },
  { days: 90,  get label() { return t('common.duration.days', { n: 90 }) } },
  { days: 365, get label() { return t('learning.daily.range.year') } },
  { days: 0,   get label() { return t('learning.daily.range.all') } },
]

export type DayRange = typeof DAY_RANGES[number]

export const DAILY_LAYOUT = () => ({
  xaxis: { type: 'date', tickformat: plotFormat('dateShortYear') }, yaxis: { title: t('learning.daily.axis'), rangemode: 'tozero' },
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
  const actual = t('learning.chart.actual')
  const model = t('learning.chart.model')
  return [
    {
      name: actual, type: 'scatter', mode: 'lines', line: { color: C.actual, width: 2 },
      x: trained.map(d => d.date), y: trained.map(d => d.kwh), connectgaps: false,
      hovertemplate: `${hoverX('dateYear')} · %{y:.1f} kWh<extra>${actual}</extra>`,
    },
    {
      name: model, type: 'scatter', mode: 'lines', line: { color: C.model, width: 2 },
      x: modelled.map(d => d.date), y: modelled.map(d => d.model_kwh),
      hovertemplate: `${hoverX('dateYear')} · %{y:.1f} kWh<extra>${model}</extra>`,
    },
    mark('excluded', t('learning.chart.excluded'), { color: C.excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
    mark('outlier', t('learning.chart.outlier'), { color: C.outlier, size: 9, symbol: 'diamond-open', line: { width: 2 } }),
    mark('suspect', t('learning.daily.suspect'), { color: C.excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
  ].filter(tr => tr.x.length)
}
