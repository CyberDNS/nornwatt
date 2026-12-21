import { describe, expect, it } from 'vitest'
import { dailyTraces } from './dailyChart'
import { C } from './testColours'
import type { LearnedDay } from './types'

const day = (n: number, status: string, model_kwh: number | null = 5): LearnedDay =>
  ({ date: `2026-11-${String(n).padStart(2, '0')}`, kwh: n, status, model_kwh })

describe('dailyTraces', () => {
  it('draws nothing without days', () => {
    expect(dailyTraces([], 90, C)).toEqual([])
  })

  it('keeps the days left out off the actual line and drops empty traces', () => {
    const traces = dailyTraces([day(1, 'used'), day(2, 'outlier'), day(3, 'no_temp', null)], 0, C)
    expect(traces.map(t => t.name)).toEqual(['Actual', 'Model', 'Dropped as outlier'])
    expect(traces[0].x).toEqual(['2026-11-01', '2026-11-03'])
    // The model line only has the days with a model value.
    expect(traces[1].x).toEqual(['2026-11-01', '2026-11-02'])
    expect(traces[2].y).toEqual([2])
  })

  it('a PV day with snow on the panels is on the line and marked', () => {
    const traces = dailyTraces([day(1, 'suspect')], 0, C)
    expect(traces.map(t => t.name)).toEqual(['Actual', 'Model', 'Snow or fog on the panels'])
  })

  it('shows the last days of the range; 0 shows all', () => {
    const days = [day(1, 'used'), day(2, 'used'), day(3, 'used')]
    expect(dailyTraces(days, 2, C)[0].x).toEqual(['2026-11-02', '2026-11-03'])
    expect(dailyTraces(days, 0, C)[0].x).toHaveLength(3)
  })
})
