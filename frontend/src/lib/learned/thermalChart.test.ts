import { describe, expect, it } from 'vitest'
import { C } from './testColours'
import { thermalLayout, thermalTraces } from './thermalChart'
import type { ThermalPoint } from './types'

const at = (minute: number, extra: Partial<ThermalPoint> = {}): ThermalPoint => ({
  t: new Date(2026, 10, 28, 10, minute).toISOString(), value: 4.5, model: 4.4, on: { cool: 0.5 }, ...extra,
})

describe('thermalTraces', () => {
  it('draws nothing without measurements', () => {
    expect(thermalTraces([], '°C', C)).toEqual([])
  })

  it('has the running share, measured and model; ambient only when the series has it', () => {
    expect(thermalTraces([at(0), at(15)], '°C', C).map(t => t.name)).toEqual(['Device running', 'Measured', 'Model'])
    expect(thermalTraces([at(0, { ambient: 21 }), at(15)], '°C', C).map(t => t.name))
      .toEqual(['Device running', 'Measured', 'Model', 'Ambient'])
  })

  it('adds up the modes into the share of the window the device ran', () => {
    const [running] = thermalTraces([at(0, { on: { cool: 0.25, heat: 0.5 } }), at(15, { on: undefined })], '°C', C)
    expect(running.y).toEqual([0.75, 0])
  })

  it('keeps the line across 16 minutes and breaks it across more', () => {
    const joined = thermalTraces([at(0), at(16)], '°C', C)
    expect(joined[1].y).toEqual([4.5, 4.5])
    const broken = thermalTraces([at(0), at(17)], '°C', C)
    expect(broken[1].y).toEqual([4.5, null, 4.5])
    expect(broken[2].y).toEqual([4.4, null, 4.4])
    // The break sits a minute after the last point before the gap.
    expect((broken[1].x as string[])[1]).toBe('2026-11-28 10:01:00')
  })
})

describe('thermalLayout', () => {
  it('draws both thresholds and names the axis after the unit', () => {
    const layout = thermalLayout({ unit: '°C', bottom_threshold: 3, top_threshold: 6 }, C)
    expect((layout.shapes as { y0: number }[]).map(s => s.y0)).toEqual([3, 6])
    expect(layout.yaxis).toEqual({ title: '°C' })
    expect(thermalLayout({ bottom_threshold: 3, top_threshold: 6 }, C).yaxis).toEqual({ title: 'value' })
  })
})
