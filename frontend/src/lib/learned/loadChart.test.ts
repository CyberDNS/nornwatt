import { describe, expect, it } from 'vitest'
import { forecastLayout, forecastTraces, hinge, scatterTraces, shapeTraces } from './loadChart'
import { C } from './testColours'
import type { LearnedCycle, LearnedDay, LevelModel, TemperatureModel } from './types'

const common = { mae_kwh: 1, r2: 0.8, n_days: 30, rho: 0.3 }
const heating: TemperatureModel = {
  ...common, mode: 'temperature', direction: 'heating', base_temp: 15, floor_kwh: 2, slope_kwh_per_k: 0.5,
}
const level: LevelModel = { ...common, mode: 'level', level_kwh: { all: 4 } }
const flat = Array(24).fill(1 / 24)

describe('hinge', () => {
  it('counts the degrees below the base when heating, none at or above it', () => {
    expect(hinge(heating, 14)).toBe(1)
    expect(hinge(heating, 15)).toBe(0)
    expect(hinge(heating, 16)).toBe(0)
  })

  it('counts the degrees above the base when cooling', () => {
    const cooling = { direction: 'cooling' as const, base_temp: 20 }
    expect(hinge(cooling, 19)).toBe(0)
    expect(hinge(cooling, 21)).toBe(1)
  })
})

describe('scatterTraces', () => {
  const days: LearnedDay[] = [
    { date: '2026-11-01', kwh: 4, status: 'used', temp: 11.2 },
    { date: '2026-11-02', kwh: 9, status: 'outlier', temp: 16.4 },
    { date: '2026-11-03', kwh: 3, status: 'used', temp: null },
  ]

  it('draws the days by status and the fitted curve over their temperatures', () => {
    const traces = scatterTraces(heating, days, C)
    // No excluded day: that trace is dropped; the day without a temperature is not counted.
    expect(traces.map(t => t.name)).toEqual(['Used for training (1)', 'Dropped as outlier (1)', 'Model'])
    const curve = traces[2]
    const x = curve.x as number[]
    const y = curve.y as number[]
    expect(x[0]).toBe(11)
    expect(x.at(-1)).toBe(17)
    expect(y[0]).toBe(2 + 0.5 * 4)
    // Flat at the floor from the base temperature on.
    expect(y[x.indexOf(15)]).toBe(2)
    expect(y.at(-1)).toBe(2)
  })

  it('draws nothing for a level model, without a model or without temperatures', () => {
    expect(scatterTraces(level, days, C)).toEqual([])
    expect(scatterTraces(null, days, C)).toEqual([])
    expect(scatterTraces(heating, [days[2]], C)).toEqual([])
  })
})

describe('shapeTraces', () => {
  it('a temperature model has heating and mild days, the weekend dotted', () => {
    const model = { ...heating, shapes: { 'active|weekday': flat, 'active|weekend': flat, idle: flat } }
    const traces = shapeTraces(model, C)
    expect(traces.map(t => t.name)).toEqual(['Heating day, weekday', 'Heating day, weekend', 'Mild day'])
    expect(traces.map(t => (t.line as { dash: string }).dash)).toEqual(['solid', 'dot', 'solid'])
    expect((traces[0].y as number[])[0]).toBeCloseTo(100 / 24)
  })

  it('names the active days after a cooling model', () => {
    const model = { ...heating, direction: 'cooling' as const, shapes: { active: flat } }
    expect(shapeTraces(model, C).map(t => t.name)).toEqual(['Cooling day'])
  })

  it('a level model without a weekday split has the shape of all days', () => {
    expect(shapeTraces({ ...level, shapes: { all: flat } }, C).map(t => t.name)).toEqual(['All days'])
    expect(shapeTraces({ ...level, shapes: { weekday: flat, weekend: flat } }, C).map(t => t.name))
      .toEqual(['Weekday', 'Weekend'])
  })

  it('draws nothing without a model', () => {
    expect(shapeTraces(null, C)).toEqual([])
  })
})

describe('forecast chart', () => {
  it('is one stepped line, nothing without points', () => {
    expect(forecastTraces([], C)).toEqual([])
    const [trace] = forecastTraces([{ t: '2026-11-28T10:15:00', kw: 1.2 }], C)
    expect(trace.x).toEqual(['2026-11-28 10:15:00'])
    expect(trace.y).toEqual([1.2])
  })

  it('marks the window a cycle in use corrects, from the time the cycle was taken', () => {
    const cycle: LearnedCycle = {
      used: true, on: true, since: '2026-11-28T09:40:00', minutes: 35, until: '2026-11-28T12:00:00',
      at: '2026-11-28T10:15:00', end: { p25: null, p50: null, p75: null },
    }
    const layout = forecastLayout(cycle, C, '2026-11-28T11:00:00')
    const shapes = layout.shapes as { x0: string, x1: string }[]
    expect(shapes).toHaveLength(1)
    expect(shapes[0].x0).toBe('2026-11-28 10:15:00')
    expect(shapes[0].x1).toBe('2026-11-28 12:00:00')
  })

  it('has no marks without a cycle or with one not in use', () => {
    expect(forecastLayout(null, C).shapes).toEqual([])
    expect(forecastLayout({ used: false, reason: 'no on/off cycle learned' }, C).annotations).toEqual([])
  })
})
