import type { ControllableDevice } from '../api'
import { describe, expect, it } from 'vitest'
import { arrivalShapes, planLayout, planTraces } from './planChart'

const at = (h: number) => new Date(2026, 11, 17, h).toISOString()
const base = { device_id: 'x', label: 'X' }

describe('planTraces', () => {
  it('draws nothing without steps', () => {
    const plot = planTraces({ ...base, category: 'battery', plan: { current_mode: 'idle', steps: [] } })
    expect(plot).toEqual({ traces: [], hasSoc: false, hasValue: false, hasPrice: false })
  })

  it('draws a battery as bars with its charge level from the measured one on', () => {
    const device: ControllableDevice = {
      ...base, category: 'battery', soc_pct: 40,
      plan: { current_mode: 'idle', steps: [
        { ts: at(10), mode: 'charge_from_pv', planned_kw: 2, soc_pct: 50, reason: 'Solar surplus' },
        { ts: at(11), mode: 'discharge', planned_kw: -1, soc_pct: 45 },
      ] },
    }
    const { traces, hasSoc, hasValue, hasPrice } = planTraces(device)
    expect([hasSoc, hasValue, hasPrice]).toEqual([true, false, false])
    expect(traces.map(t => t.type)).toEqual(['bar', 'scatter'])
    expect(traces[0].y).toEqual([2, -1])
    expect((traces[0].customdata as string[])[0]).toBe('<br>Solar surplus')
    // The line starts at the measured level; each step's level is at its end.
    expect(traces[1].y).toEqual([40, 50, 45])
    expect((traces[1].x as string[])[1]).toBe('2026-12-17 11:00:00')
    expect((traces[1].x as string[])[2]).toBe('2026-12-17 11:15:00')
  })

  it('draws a threshold device with its expected value and band', () => {
    const device: ControllableDevice = {
      ...base, category: 'thermal_load', unit: '°C', bottom_threshold: 4, top_threshold: 8,
      plan: { current_mode: 'run', steps: [{ ts: at(10), mode: 'run', planned_kw: 0.3, predicted_value: 6.5 }] },
    }
    const plot = planTraces(device)
    expect([plot.hasSoc, plot.hasValue]).toEqual([false, true])
    const layout = planLayout(device, plot) as { shapes: { y0: number }[], yaxis2: { ticksuffix: string } }
    expect(layout.shapes.map(s => s.y0)).toEqual([4, 8])
    expect(layout.yaxis2.ticksuffix).toBe(' °C')
  })

  it("draws a car's prices, and from its expected arrival on while it is away", () => {
    const device: ControllableDevice = {
      ...base, category: 'vehicle', soc_pct: 66,
      expected: { charger_id: 'cp', from: at(11), soc_pct: 55, probability: 0.8, target_soc_pct: 80, target_by: at(18) },
      plan: { current_mode: 'idle', steps: [
        { ts: at(10), mode: 'idle', planned_kw: 0, soc_pct: 55, price: 0.25 },
        { ts: at(11), mode: 'charge_from_grid', planned_kw: 11, soc_pct: 70, price: 0.2 },
      ] },
    }
    const plot = planTraces(device)
    expect(plot.hasPrice).toBe(true)
    const soc = plot.traces.find(t => t.yaxis === 'y2')!
    // The step that ends at the arrival is left out; the line starts there with the expected level.
    expect(soc.y).toEqual([55, 70])
    expect(plot.traces.find(t => t.yaxis === 'y3')!.y).toEqual([25, 20])
    expect(arrivalShapes(device).shapes).toHaveLength(1)
    expect(planLayout(device, plot).yaxis).toEqual({ title: 'kW', rangemode: 'nonnegative' })
  })

  it('leaves a gap in a car\'s level where it is away and draws no line without levels', () => {
    const steps = [
      { ts: at(10), mode: 'idle', planned_kw: 0, soc_pct: 90 },
      { ts: at(11), mode: 'idle', planned_kw: 0, soc_pct: null },
      { ts: at(12), mode: 'charge_from_grid', planned_kw: 11, soc_pct: 70 },
    ]
    const car: ControllableDevice = { ...base, category: 'vehicle', soc_pct: 90, plan: { current_mode: 'idle', steps } }
    expect(planTraces(car).traces[1].y).toEqual([90, 90, null, 70])
    const none = steps.map(s => ({ ...s, soc_pct: null }))
    expect(planTraces({ ...car, plan: { current_mode: 'idle', steps: none } }).hasSoc).toBe(false)
  })

  it('marks no arrival for a car that is plugged in', () => {
    const device: ControllableDevice = { ...base, category: 'vehicle', plan: { current_mode: 'idle', steps: [{ ts: at(10), mode: 'idle', planned_kw: 0 }] } }
    expect(arrivalShapes(device)).toEqual({ shapes: [], annotations: [] })
  })
})
