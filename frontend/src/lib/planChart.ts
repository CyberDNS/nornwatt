// The plan of one controllable device as a small chart (ControllableDeviceCard):
// the planned power per step as bars in the colour of what the device does,
// the charge level or the value it is kept at as a line, a car's prices
// faintly behind, and the arrival of a car that is away.
import type { ControllableDevice } from '../api'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { meaning, series } from './chartTheme'
import { shownUnit, toShownIn, wrapLines } from './format'
import { priceHover, priceValue } from './money'
import { hoverX, plotTime } from './plotTime'

type Trace = Record<string, unknown>
type Layout = Record<string, unknown>

const IDLE_COLOR = 'rgba(130,130,130,0.18)'
const PRICE_COLOR = 'rgba(130,130,130,0.75)'

// The intents in their colours of meaning (lib/chartTheme meaning()), not
// a group's: running / discharging, charging from solar, from the grid,
// at full speed, feeding in.
function modeColor(): Record<string, string> {
  const m = meaning()
  return {
    run: m.run, charge_from_pv: m.solar, charge_from_grid: m.grid, charge_phase2: m.boost,
    force_charging: m.boost, discharge: m.run, grid_feed_in: m.feedIn, idle: IDLE_COLOR, standby: IDLE_COLOR,
  }
}

/** A charge level, the same in every chart. */
const socColor = () => series().soc

export interface PlanTraces {
  traces: Trace[]
  /** A charge level is drawn (right axis in %). */
  hasSoc: boolean
  /** The expected value of a threshold device is drawn (right axis in its unit). */
  hasValue: boolean
  /** A car's prices are drawn. */
  hasPrice: boolean
}

export function planTraces(device: ControllableDevice): PlanTraces {
  const steps = device.plan?.steps ?? []
  if (!steps.length) return { traces: [], hasSoc: false, hasValue: false, hasPrice: false }

  const xs     = steps.map(s => plotTime(s.ts))
  const ys     = steps.map(s => s.planned_kw ?? 0)
  const modes = modeColor()
  const colors = steps.map(s => modes[s.mode] ?? IDLE_COLOR)

  const traces: Trace[] = [{
    type: 'bar',
    x: xs,
    y: ys,
    marker: { color: colors },
    // The plan's reason for the slot (plugins/milp_highs/explain.py).
    customdata: steps.map(s => (s.reason ? '<br>' + wrapLines(backendText(s.reason)).join('<br>') : '')),
    hovertemplate: `${hoverX('time')}  %{y:.3f} kW%{customdata}<extra></extra>`,
  }]

  // Planned state of charge: each step's value is the level at its end;
  // the line starts at the measured level.
  // A car that is away: from its expected arrival on, at the level it is
  // expected to come home with.
  const arrival = device.expected?.from ? new Date(device.expected.from).getTime() : null
  const socSteps = steps.filter(s => s.soc_pct != null)
  if (socSteps.length) {
    const end = (i: number) => (i + 1 < steps.length ? steps[i + 1].ts
      : new Date(new Date(steps[i].ts).getTime() + 15 * 60000).toISOString())
    const x: string[] = [], y: (number | null | undefined)[] = []
    if (arrival != null && device.expected?.from) { x.push(plotTime(device.expected.from)); y.push(device.expected.soc_pct) }
    else if (device.soc_pct != null) { x.push(xs[0]); y.push(device.soc_pct) }
    steps.forEach((s, i) => {
      if (s.soc_pct == null || (arrival != null && new Date(end(i)).getTime() <= arrival)) return
      x.push(plotTime(end(i)))
      y.push(s.soc_pct)
    })
    traces.push({
      type: 'scatter', mode: 'lines', yaxis: 'y2', x, y,
      line: { color: socColor(), width: 1.8 },
      hovertemplate: `${hoverX('time')}  %{y:.0f} %<extra>${t('plan.chart.stateOfCharge')}</extra>`,
    })
  }
  // A load kept between two thresholds: the value the plan expects (temperature).
  const valueSteps = steps.filter(s => s.predicted_value != null)
  if (valueSteps.length) {
    traces.push({
      type: 'scatter', mode: 'lines', yaxis: 'y2',
      x: valueSteps.map(s => plotTime(s.ts)), y: valueSteps.map(s => toShownIn(device.unit, s.predicted_value)),
      line: { color: socColor(), width: 1.8 },
      hovertemplate: `${hoverX('time')}  %{y:.1f} ${shownUnit(device.unit)}<extra>${t('plan.chart.expected')}</extra>`,
    })
  }
  // A car: the import price of each step, faint, on an axis of its own.
  const priceSteps = device.category === 'vehicle' ? steps.filter(s => s.price != null) : []
  if (priceSteps.length) {
    traces.push({
      type: 'scatter', mode: 'lines', yaxis: 'y3', line: { color: PRICE_COLOR, width: 1, shape: 'hv' },
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
      x: priceSteps.map(s => plotTime(s.ts)), y: priceSteps.map(s => priceValue(s.price ?? 0)),
      hovertemplate: `${hoverX('time')}  ${priceHover()}<extra>Price</extra>`,
=======
      x: priceSteps.map(s => plotTime(s.ts)), y: priceSteps.map(s => (s.price ?? 0) * 100),
      hovertemplate: `${hoverX('time')}  %{y:.1f} ct/kWh<extra>${t('plan.chart.price')}</extra>`,
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
    })
  }
  return { traces, hasSoc: socSteps.length > 0, hasValue: valueSteps.length > 0, hasPrice: priceSteps.length > 0 }
}

/** The expected arrival of a car that is away: a dashed line in the chart. */
export function arrivalShapes(device: ControllableDevice): { shapes: Layout[], annotations: Layout[] } {
  const from = device.expected?.from
  if (!from || !(device.plan?.steps ?? []).length) return { shapes: [], annotations: [] }
  const x = plotTime(from)
  return {
    shapes: [{ type: 'line', xref: 'x', yref: 'paper', x0: x, x1: x, y0: 0, y1: 1,
      line: { color: socColor(), width: 1.2, dash: 'dash' } }],
    annotations: [{ x, xref: 'x', y: 1, yref: 'paper', text: t('plan.chart.arrival'), showarrow: false,
      xanchor: 'left', yanchor: 'top', font: { size: 9, color: socColor() } }],
  }
}

/** The layout of the plan's chart for *plot* (planTraces of *device*). */
export function planLayout(device: ControllableDevice, plot: PlanTraces): Layout {
  const isVehicle = device.category === 'vehicle'
  return {
    yaxis: { title: 'kW', ...(isVehicle ? { rangemode: 'nonnegative' } : {}) },
    bargap: 0.05,
    ...(plot.hasPrice ? {
      yaxis3: { overlaying: 'y', side: 'right', visible: false, fixedrange: true, rangemode: 'tozero' },
    } : {}),
    ...(isVehicle ? arrivalShapes(device) : {}),
    ...(plot.hasSoc ? {
      margin: { t: 4, r: 36, b: 36, l: 50 },
      yaxis2: {
        overlaying: 'y', side: 'right', range: [0, 100], fixedrange: true,
        showgrid: false, ticksuffix: ' %', tickvals: [0, 50, 100],
        tickfont: { color: socColor() },
      },
    } : plot.hasValue ? {
      margin: { t: 4, r: 44, b: 36, l: 50 },
      yaxis2: {
        overlaying: 'y', side: 'right', fixedrange: true, showgrid: false,
        ticksuffix: ' ' + shownUnit(device.unit), nticks: 4, tickfont: { color: socColor() },
      },
      // The band the value is kept in.
      shapes: [device.bottom_threshold, device.top_threshold].filter(y => y != null).map(y => toShownIn(device.unit, y)).map(y => ({
        type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y2', y0: y, y1: y,
        line: { color: socColor(), width: 1, dash: 'dot' },
      })),
    } : {}),
  }
}
