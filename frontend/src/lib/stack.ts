// Several devices in one stacked chart: the largest get a colour of their
// own, the rest are added up, so a house with twenty plugs stays readable.
import { colorway, series } from './chartTheme'

export interface StackSeries {
  id: string
  label: string
  /** Power per step, kW. */
  kw: number[]
  /** Energy over all steps, kWh. */
  kwh: number
}

export interface Stacked {
  shown: (StackSeries & { color: string })[]
  /** What the chart adds up as "Others". */
  others: StackSeries[]
}

export const MAX_STACKED = 7

/** The series sorted by energy, each with its colour; beyond *max* they are "others". */
export function stack(all: StackSeries[], max = MAX_STACKED): Stacked {
  const sorted = [...all].filter(s => s.kwh > 0.0005).sort((a, b) => b.kwh - a.kwh)
  const colors = colorway()
  // One more than fits is shown as itself rather than as "Others (1)".
  const cut = sorted.length > max + 1 ? max : sorted.length
  return {
    shown: sorted.slice(0, cut).map((s, i) => ({ ...s, color: colors[i % colors.length] })),
    others: sorted.slice(cut),
  }
}

/** Stacked areas of the series over *x*, the others as one grey area on top. */
export function stackTraces(x: string[], stacked: Stacked, hover = '%{x|%a %H:%M}'): Record<string, unknown>[] {
  const area = (name: string, y: number[], color: string, custom?: string[]) => ({
    name, x, y, mode: 'lines', stackgroup: 'use', line: { width: 0.6, color, shape: 'hv' }, fillcolor: color,
    customdata: custom,
    hovertemplate: `${hover}  %{y:.2f} kW${custom ? '%{customdata}' : ''}<extra>${name}</extra>`,
  })
  const traces = stacked.shown.map(s => area(s.label, s.kw, s.color))
  if (stacked.others.length) {
    const y = x.map((_, i) => stacked.others.reduce((a, s) => a + (s.kw[i] ?? 0), 0))
    // The largest of the others at this step, named in the tooltip.
    const custom = x.map((_, i) => stacked.others
      .map(s => ({ label: s.label, kw: s.kw[i] ?? 0 }))
      .filter(s => s.kw >= 0.01).sort((a, b) => b.kw - a.kw).slice(0, 5)
      .map(s => `<br>${s.label} ${s.kw.toFixed(2)} kW`).join(''))
    traces.push(area(`Others (${stacked.others.length})`, y, series().neutral, custom))
  }
  return traces
}
