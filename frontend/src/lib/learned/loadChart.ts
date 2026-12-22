// The charts of a consumption forecast: daily energy against temperature,
// the hourly shape, and the forecast with its on/off cycle marks.
import { cycleMarks } from '../cycle'
import { fmtClock, fmtDayDateYear, temperatureUnit, toShown } from '../format'
import { hoverX, localDay, plotFormat, plotTime } from '../plotTime'
import type { FitColours } from './colours'
import type { ConsumptionModel, ForecastPoint, Layout, LearnedCycle, LearnedDay, TemperatureModel, Trace } from './types'

/** Degrees beyond the base temperature on the side the model heats or cools on. */
export function hinge(model: Pick<TemperatureModel, 'direction' | 'base_temp'>, t: number): number {
  return model.direction === 'cooling'
    ? Math.max(0, t - model.base_temp)
    : Math.max(0, model.base_temp - t)
}

export const SCATTER_LAYOUT = () => ({
  xaxis: { title: `Daily mean outdoor temperature (${temperatureUnit()})` }, yaxis: { title: 'kWh/day', rangemode: 'tozero' },
  hovermode: 'closest',
})

/** Daily energy against temperature: the days by what the fit did with them,
 *  and the fitted curve over their temperature range.  Only for a temperature model. */
export function scatterTraces(model: ConsumptionModel | null, allDays: LearnedDay[], C: FitColours): Trace[] {
  const days = allDays.filter((d): d is LearnedDay & { temp: number } => d.temp != null)
  if (!model || model.mode !== 'temperature' || !days.length) return []
  const pts = (status: string, name: string, marker: Record<string, unknown>) => {
    const rows = days.filter(d => d.status === status)
    return {
      name: `${name} (${rows.length})`, type: 'scatter', mode: 'markers', marker,
      x: rows.map(d => toShown('temperature', d.temp)), y: rows.map(d => d.kwh), text: rows.map(d => fmtDayDateYear(localDay(d.date))),
      hovertemplate: `%{text}<br>%{x:.1f} ${temperatureUnit()} · %{y:.1f} kWh<extra>` + name + '</extra>',
    }
  }
  const temps = days.map(d => d.temp)
  const lo = Math.floor(Math.min(...temps))
  const hi = Math.ceil(Math.max(...temps))
  const xs: number[] = []
  for (let t = lo; t <= hi; t += 0.5) xs.push(t)
  return [
    pts('excluded', 'Excluded', { color: C.excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
    pts('used', 'Used for training', { color: C.actual, size: 6, opacity: 0.65 }),
    pts('outlier', 'Dropped as outlier', { color: C.outlier, size: 9, symbol: 'diamond-open', line: { width: 2 } }),
    {
      name: 'Model', type: 'scatter', mode: 'lines', line: { color: C.model, width: 2.5 },
      x: xs.map(t => toShown('temperature', t)), y: xs.map(t => model.floor_kwh + model.slope_kwh_per_k * hinge(model, t)),
      hovertemplate: `%{x:.1f} ${temperatureUnit()} · %{y:.1f} kWh<extra>Model</extra>`,
    },
  ].filter(t => t.x.length)
}

const HOURS_3 = [0, 3, 6, 9, 12, 15, 18, 21]

export const SHAPE_LAYOUT = () => ({
  xaxis: { title: 'Local hour', tickmode: 'array', tickvals: HOURS_3, ticktext: HOURS_3.map(h => fmtClock(h)) }, yaxis: { title: '% of daily energy', rangemode: 'tozero' },
})

/** The share of the day's energy per hour, one line per kind of day the model
 *  has a shape for (weekend dotted); without a weekday split, the shape of all days. */
export function shapeTraces(model: ConsumptionModel | null, C: FitColours): Trace[] {
  const shapes = model?.shapes ?? {}
  const hours = Array.from({ length: 24 }, (_, h) => h)
  const line = (key: string, name: string, color: string, dash: string): Trace | undefined => shapes[key] && {
    name, type: 'scatter', mode: 'lines', line: { color, width: 2, dash },
    x: hours, y: shapes[key].map(v => v * 100), customdata: hours.map(h => fmtClock(h)),
    hovertemplate: '%{customdata} · %{y:.1f} % of the day<extra>' + name + '</extra>',
  }
  const active = model?.direction === 'cooling' ? 'Cooling day' : 'Heating day'
  const traces = model?.mode === 'temperature'
    ? [
        line('active|weekday', `${active}, weekday`, C.active, 'solid') ?? line('active', active, C.active, 'solid'),
        line('active|weekend', `${active}, weekend`, C.active, 'dot'),
        line('idle|weekday', 'Mild day, weekday', C.idle, 'solid') ?? line('idle', 'Mild day', C.idle, 'solid'),
        line('idle|weekend', 'Mild day, weekend', C.idle, 'dot'),
      ]
    : [
        line('weekday', 'Weekday', C.active, 'solid') ?? line('all', 'All days', C.active, 'solid'),
        line('weekend', 'Weekend', C.active, 'dot'),
      ]
  return traces.filter((t): t is Trace => !!t)
}

/** The forecast as a stepped line. */
export function forecastTraces(points: ForecastPoint[], C: FitColours): Trace[] {
  if (!points.length) return []
  return [{
    name: 'Forecast', type: 'scatter', mode: 'lines',
    line: { color: C.model, width: 2, shape: 'hv' },
    // The first hours may be 15-minute points (short-term cycle forecast).
    x: points.map(p => plotTime(p.t)), y: points.map(p => p.kw),
    hovertemplate: `${hoverX('dayTime')} · %{y:.2f} kW<extra></extra>`,
  }]
}

/** The forecast chart's layout: with a cycle in use, the window it corrects
 *  and the expected stop or start (from the cycle's own time, else *now*). */
export function forecastLayout(
  cycle: LearnedCycle | null | undefined, C: FitColours, now: string = new Date().toISOString(),
): Layout {
  const marks = cycle?.used && cycle.until ? cycleMarks(cycle, cycle.at ?? now, 0, 1, C.model) : null
  return {
    xaxis: { type: 'date', tickformat: plotFormat('hour') }, yaxis: { title: 'kW', rangemode: 'tozero' },
    shapes: marks?.shapes ?? [], annotations: marks?.annotations ?? [],
  }
}
