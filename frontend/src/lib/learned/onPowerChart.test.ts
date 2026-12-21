import { describe, expect, it } from 'vitest'
import { measuredRuns, onPowerTraces } from './onPowerChart'
import { C } from './testColours'
import type { OnPowerRun } from './types'

const run = (hour: number, median_w: number | null): OnPowerRun => ({
  start: `2026-11-28T${String(hour).padStart(2, '0')}:00:00+00:00`,
  end: `2026-11-28T${String(hour).padStart(2, '0')}:30:00+00:00`, running_h: 0.5, median_w,
})

describe('onPowerTraces', () => {
  it('leaves out the runs without a measured power', () => {
    const runs = [run(8, 120), run(9, null), run(10, 130)]
    expect(measuredRuns(runs)).toHaveLength(2)
    expect(measuredRuns(undefined)).toEqual([])
    const [bars] = onPowerTraces({ recent_runs: runs }, C)
    expect(bars.y).toEqual([120, 130])
    expect(bars.customdata).toEqual([30, 30])
  })

  it('draws the learned and configured value across the runs, each only when known', () => {
    const runs = [run(8, 120), run(10, 130)]
    expect(onPowerTraces({ recent_runs: runs }, C).map(t => t.name)).toEqual(['Median while running'])
    expect(onPowerTraces({ recent_runs: runs, configured_w: 100 }, C).map(t => t.name))
      .toEqual(['Median while running', 'Configured'])
    const traces = onPowerTraces({ recent_runs: runs, learned_w: 125, configured_w: 100 }, C)
    expect(traces.map(t => t.name)).toEqual(['Median while running', 'Learned', 'Configured'])
    expect(traces[1].x).toEqual([runs[0].start, runs[1].start])
    expect(traces[1].y).toEqual([125, 125])
  })
})
