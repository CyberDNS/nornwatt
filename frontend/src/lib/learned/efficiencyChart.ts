// A battery's efficiency model: the windows of its energy balance with what
// the fit leaves unexplained, and the chart of SoC and power.
import { t } from '../../i18n'
import { hoverX, plotFormat, plotTime } from '../plotTime'
import type { FitColours } from './colours'
import type { BalanceWindow, EfficiencyBalance, EfficiencyMeasured, EfficiencyPoint, Layout, Trace } from './types'

export interface WindowRow extends BalanceWindow {
  hours: number
  /** What the fitted model leaves unexplained (kWh); null without a fit. */
  resid: number | null
}

/** Each window, newest first, with its length and what the fitted model
 *  leaves unexplained. */
export function windowRows(
  windows: BalanceWindow[], bal: EfficiencyBalance | null, measured: EfficiencyMeasured | null | undefined,
): WindowRow[] {
  return [...windows].reverse().map(w => {
    const hours = (new Date(w.end).getTime() - new Date(w.start).getTime()) / 3600000
    if (!bal) return { ...w, hours, resid: null }
    // The fixed loss while converting counts for the hours the window
    // charged or discharged (unknown for windows from hourly rows).
    // With the conversion measured at the battery the efficiency is per direction.
    const m = bal.efficiency_given ? measured : null
    const etaC = m?.charge?.efficiency ?? bal.efficiency
    const etaD = m?.discharge?.efficiency ?? bal.efficiency
    const resid = etaC * (w.energy_in_kwh - (bal.charge_loss_w ?? 0) / 1000 * (w.charge_hours ?? 0))
      - (w.energy_out_kwh + (bal.discharge_loss_w ?? 0) / 1000 * (w.discharge_hours ?? 0)) / etaD
      - bal.self_consumption_w / 1000 * hours - (w.delta_stored_kwh ?? 0)
    return { ...w, hours, resid }
  })
}

/** Power as bars (kW, + charging) on the second axis, the SoC as a stepped line. */
export function socTraces(rows: EfficiencyPoint[], C: FitColours): Trace[] {
  if (!rows.length) return []
  const x = rows.map(r => plotTime(r.t))
  const soc = t('learning.efficiency.chart.soc')
  return [
    { name: t('learning.efficiency.chart.power'), type: 'bar', x, y: rows.map(r => r.power_w / 1000), yaxis: 'y2',
      marker: { color: C.power }, width: 15 * 60000, offset: 0,
      hovertemplate: `${hoverX('dateTime')} · %{y:.2f} kW<extra>${t('learning.efficiency.chart.powerShort')}</extra>` },
    { name: soc, type: 'scatter', mode: 'lines', x, y: rows.map(r => r.soc_pct),
      line: { color: C.actual, width: 2, shape: 'hv' },
      hovertemplate: `${hoverX('dateTime')} · %{y:.0f} %<extra>${soc}</extra>` },
  ]
}

/** The windows that reach into the series as alternating bands, and a
 *  symmetric power axis (at least ± 0.5 kW) whose zero sits at 50 % SoC. */
export function socLayout(rows: EfficiencyPoint[], windows: BalanceWindow[], C: FitColours): Layout {
  const first = rows.length ? new Date(rows[0].t).getTime() : 0
  const shapes = windows
    .filter(w => new Date(w.end).getTime() >= first)
    .map((w, i) => ({ type: 'rect', xref: 'x', yref: 'paper', y0: 0, y1: 1,
                      x0: plotTime(w.start), x1: plotTime(w.end),
                      fillcolor: i % 2 ? C.window : C.windowAlt, line: { width: 0 }, layer: 'below' }))
  // Symmetric power axis: its zero sits at 50 % SoC.
  const kw = Math.max(0.5, ...rows.map(r => Math.abs(r.power_w) / 1000)) * 1.05
  return {
    xaxis: { type: 'date', tickformat: plotFormat('dateTime') },
    yaxis: { title: t('learning.efficiency.chart.socAxis'), range: [0, 100] },
    yaxis2: { overlaying: 'y', side: 'right', showgrid: false, zeroline: true, range: [-kw, kw], ticksuffix: ' kW' },
    shapes, bargap: 0, margin: { t: 10, r: 55, b: 60, l: 50 },
  }
}
