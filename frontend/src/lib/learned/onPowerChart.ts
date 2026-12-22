// The chart of a switched load's power while on: the median of each run
// against the learned and the configured value.
import { t } from '../../i18n'
import type { FitColours } from './colours'
import type { OnPowerRun, Trace } from './types'

export const ON_POWER_LAYOUT = {
  margin: { t: 10, r: 10, b: 40, l: 50 },
  yaxis: { title: 'W', rangemode: 'tozero' },
  legend: { orientation: 'h', y: -0.25 },
  bargap: 0.3,
}

/** The runs with a measured power. */
export function measuredRuns(runs: OnPowerRun[] | undefined): OnPowerRun[] {
  return (runs ?? []).filter(r => r.median_w != null)
}

/** A bar per measured run, and the learned and configured value as lines
 *  from the first to the last run, each when it is known. */
export function onPowerTraces(
  item: { recent_runs?: OnPowerRun[], learned_w?: number | null, configured_w?: number | null }, C: FitColours,
): Trace[] {
  const runs = measuredRuns(item.recent_runs)
  const span = [runs[0]?.start, runs.at(-1)?.start]
  return [{
    type: 'bar', name: t('learning.onPower.chart.median'),
    x: runs.map(r => r.start), y: runs.map(r => r.median_w),
    customdata: runs.map(r => Math.round(r.running_h * 60)),
    hovertemplate: `${t('learning.onPower.chart.hover', { power: '%{y:.0f} W', minutes: '%{customdata}' })}<extra></extra>`,
    marker: { color: C.actual },
  }, ...(item.learned_w != null ? [{
    type: 'scatter', mode: 'lines', name: t('learning.onPower.chart.learned'), x: span,
    y: [item.learned_w, item.learned_w], line: { color: C.model, width: 2 },
  }] : []), ...(item.configured_w != null ? [{
    type: 'scatter', mode: 'lines', name: t('learning.onPower.chart.configured'), x: span,
    y: [item.configured_w, item.configured_w],
    line: { color: C.configured, width: 2, dash: 'dot' },
  }] : [])]
}
