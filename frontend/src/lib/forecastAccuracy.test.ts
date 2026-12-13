import { describe, expect, it } from 'vitest'
import type { AccuracyData } from './forecastAccuracy'
import { accuracyTraces, dailyTraces, deviationText, leadLabel, outsideHours, pickLead, rangeText } from './forecastAccuracy'

const metric = (actual: (number | null)[], fc: Record<string, (number | null)[]>, dev: Record<string, { value: number | null; days: number }>) =>
  ({ actual, forecast: fc, deviation: dev })
const data: AccuracyData = {
  start: '2026-12-01T23:00:00+00:00', end: '2026-12-02T01:00:00+00:00', days: 7,
  t: ['2026-12-01T23:00:00+00:00', '2026-12-02T00:00:00+00:00'],
  leads: [0, 1, 2],
  price: metric([0.2, 0.25], { 0: [0.2, 0.24], 1: [0.18, null], 2: [null, null] },
    { 0: { value: 0.005, days: 1 }, 1: { value: 0.02, days: 1 }, 2: { value: null, days: 0 } }),
  solar: metric([0, 1], { 0: [0, 1.2], 1: [0, 0.8], 2: [0, 2] },
    { 0: { value: 2.345, days: 3 }, 1: { value: 4, days: 1 }, 2: { value: null, days: 0 } }),
  load: metric([0.5, 0.6], { 0: [0.5, 0.5], 1: [0.4, 0.7], 2: [0.5, 0.5] },
    { 0: { value: 1, days: 2 }, 1: { value: 1, days: 2 }, 2: { value: 1, days: 2 } }),
}
const colors = { price: '#ff0000', solar: '#00ff00', load: '#0000ff' }

describe('forecast accuracy', () => {
  it('names the days ahead', () => {
    expect([0, 1, 2, 5].map(leadLabel)).toEqual(['Same day', '1 day ahead', '2 days ahead', '5 days ahead'])
  })

  it('keeps the chosen lead, else falls back to 1 day ahead, else the first', () => {
    expect(pickLead([0, 1, 2], 2)).toBe(2)
    expect(pickLead([0, 1, 2], 4)).toBe(1)
    expect(pickLead([0, 2], 4)).toBe(0)
    expect(pickLead([], 1)).toBeNull()
  })

  it('states the average deviation in ct/kWh and kWh per day', () => {
    expect(deviationText(data, 'price', 1)).toMatch(/^Off by 2[.,]0 ct\/kWh on average · 1 day$/)
    expect(deviationText(data, 'solar', 0)).toMatch(/^Off by 2[.,]3 kWh per day on average · 3 days$/)
    expect(deviationText(data, 'price', 2)).toBe('Not enough recorded yet')
    expect(deviationText(null, 'load', 1)).toBe('Not enough recorded yet')
  })

  it('draws the chosen forecast and the real values, with gaps and prices in ct', () => {
    const traces = accuracyTraces(data, 'price', 1, colors)
    expect(traces.map(t => t.name)).toEqual(['Forecast made 1 day ahead', 'Price applied'])
    expect(traces[0].y).toEqual([18, null])
    expect(traces[0].connectgaps).toBe(false)
    expect(traces[1].y).toEqual([20, 25])
  })

  it('shades the expected range of an estimated price and marks the hours outside it', () => {
    const ranged: AccuracyData = {
      ...data,
      price: { ...data.price, range: { 1: { low: [0.19, 0.2], high: [0.21, 0.24], inside: 1, hours: 2 }, 0: null } },
    }
    expect(outsideHours(ranged, 1)).toEqual([1]) // 0.25 above 0.24
    expect(outsideHours(ranged, 0)).toEqual([])
    expect(rangeText(ranged, 1)).toBe('Inside the expected range 50 % of the hours (8 of 10 expected)')
    expect(rangeText(ranged, 0)).toBe('')
    const traces = accuracyTraces(ranged, 'price', 1, colors)
    expect(traces.map(t => t.name)).toEqual(['Where 8 of 10 prices were expected',
      'Forecast made 1 day ahead', 'Price applied', 'Outside the range'])
    // One closed shape: along the low edge per hour, back along the high edge.
    expect((traces[0].y as number[]).map(v => (v == null ? v : Math.round(v * 10) / 10)))
      .toEqual([19, 19, 20, 20, 24, 24, 21, 21, null])
    expect(traces[3].y).toEqual([25])
    // An hour without a range splits the shading instead of bridging it.
    const gap: AccuracyData = {
      ...data,
      price: { ...data.price, range: { 1: { low: [0.19, null], high: [0.21, null], inside: 1, hours: 1 } } },
    }
    expect(accuracyTraces(gap, 'price', 1, colors)[0].y).toHaveLength(5)
  })

  it('sums solar and consumption per whole day for the bars', () => {
    const t = Array.from({ length: 30 }, (_, k) => new Date(2026, 11, 7, k).toISOString())
    const day: AccuracyData = {
      ...data, t,
      solar: metric(t.map(() => 1), { 1: t.map((_, k) => (k === 3 ? null : 2)) }, {}),
    }
    const [fc, real] = dailyTraces(day, 'solar', 1, colors)
    expect(fc.x).toEqual(['2026-12-07', '2026-12-08'])
    // The first day misses an hour of forecast: no bar; the second is not over: no bars.
    expect(fc.y).toEqual([null, null])
    expect(real.y).toEqual([24, null])
  })

  it('draws nothing without data', () => {
    expect(accuracyTraces(null, 'solar', 1, colors)).toEqual([])
  })
})
