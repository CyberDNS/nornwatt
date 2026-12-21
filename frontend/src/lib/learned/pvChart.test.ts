import { describe, expect, it } from 'vitest'
import { pvForecastTraces } from './pvChart'
import { C } from './testColours'

const t = new Date(2026, 5, 21, 12, 40).toISOString()

describe('pvForecastTraces', () => {
  it('draws nothing without a forecast', () => {
    expect(pvForecastTraces([], C)).toEqual([])
  })

  it('draws cloud cover and the forecast at the start of each hour', () => {
    const traces = pvForecastTraces([{ t, kw: 3, model_kw: 3, cloud: 40 }], C)
    expect(traces.map(tr => tr.name)).toEqual(['Cloud cover', 'Forecast'])
    expect(traces[0].x).toEqual(['2026-06-21 12:00:00'])
    expect(traces[0].y).toEqual([40])
  })

  it('adds the uncorrected model only when the correction is more than 0.01 kW', () => {
    const names = (kw: number) => pvForecastTraces([{ t, kw, model_kw: 3 }], C).map(tr => tr.name)
    expect(names(3.01)).toHaveLength(2)
    expect(names(3.02)).toEqual(['Cloud cover', 'Forecast', 'Before the correction'])
    expect(names(2.98)).toContain('Before the correction')
  })
})
