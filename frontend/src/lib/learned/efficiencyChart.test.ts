import { describe, expect, it } from 'vitest'
import { socLayout, socTraces, windowRows } from './efficiencyChart'
import { C } from './testColours'
import type { BalanceWindow, EfficiencyBalance, EfficiencyPoint } from './types'

const balance: EfficiencyBalance = {
  efficiency: 0.9, round_trip: 0.81, self_consumption_w: 10, confident: true,
  windows: 6, days: 12, energy_in_kwh: 60, rms_error_kwh: 0.1,
}
const win = (day: number, extra: Partial<BalanceWindow> = {}): BalanceWindow => ({
  start: `2026-11-${day}T00:00:00Z`, end: `2026-11-${day}T20:00:00Z`,
  energy_in_kwh: 10, energy_out_kwh: 7.2, delta_stored_kwh: 0.5, ...extra,
})
/** A direction measured at the battery. */
const dir = { efficiency: 0.9, loss_w: 0, loss_se_w: 0, hours: 1, min_w: 0, max_w: 0, confident: true }
const point = (hour: number, power_w: number): EfficiencyPoint =>
  ({ t: new Date(2026, 10, 12, hour).toISOString(), soc_pct: 50, power_w })

describe('windowRows', () => {
  it('lists the newest window first, with its hours', () => {
    const rows = windowRows([win(10), win(11)], balance, null)
    expect(rows.map(r => r.start)).toEqual(['2026-11-11T00:00:00Z', '2026-11-10T00:00:00Z'])
    expect(rows[0].hours).toBe(20)
  })

  it('leaves unexplained what efficiency and self-consumption do not account for', () => {
    // 0.9 × 10 in − 7.2 out ÷ 0.9 − 10 W × 20 h − 0.5 stored = 9 − 8 − 0.2 − 0.5
    expect(windowRows([win(10)], balance, null)[0].resid).toBeCloseTo(0.3)
  })

  it('takes the conversion loss off for the hours the window converted', () => {
    const b = { ...balance, charge_loss_w: 100, discharge_loss_w: 90 }
    // 0.9 × (10 − 0.1 × 5) − (7.2 + 0.09 × 4) ÷ 0.9 − 0.2 − 0.5
    expect(windowRows([win(10, { charge_hours: 5, discharge_hours: 4 })], b, null)[0].resid).toBeCloseTo(-0.55)
    // Hours unknown (a window from hourly rows): no loss taken off.
    expect(windowRows([win(10)], b, null)[0].resid).toBeCloseTo(0.3)
  })

  it('uses the efficiency measured at the battery per direction only when the balance was given it', () => {
    const m = { charge: { ...dir, efficiency: 0.95 }, discharge: { ...dir, efficiency: 0.96 } }
    expect(windowRows([win(10)], balance, m)[0].resid).toBeCloseTo(0.3)
    // 0.95 × 10 − 7.2 ÷ 0.96 − 0.2 − 0.5
    expect(windowRows([win(10)], { ...balance, efficiency_given: true }, m)[0].resid).toBeCloseTo(1.3)
  })

  it('has no residual without a fit', () => {
    expect(windowRows([win(10)], null, null)[0].resid).toBeNull()
  })
})

describe('SoC chart', () => {
  it('draws power in kW and the SoC, nothing without a series', () => {
    expect(socTraces([], C)).toEqual([])
    const traces = socTraces([point(10, 1500), point(11, -500)], C)
    expect(traces.map(t => t.name)).toEqual(['Power (kW, + charging)', 'SoC'])
    expect(traces[0].y).toEqual([1.5, -0.5])
  })

  it('makes the power axis symmetric around the largest power, at least ± 0.5 kW', () => {
    const range = (rows: EfficiencyPoint[]) => (socLayout(rows, [], C).yaxis2 as { range: number[] }).range
    expect(range([point(10, 1000), point(11, -2000)])).toEqual([-2.1, 2.1])
    expect(range([point(10, 100)])).toEqual([-0.525, 0.525])
    expect(range([])).toEqual([-0.525, 0.525])
  })

  it('shades only the windows that reach into the series', () => {
    const before = { ...win(10), start: new Date(2026, 10, 11, 0).toISOString(), end: new Date(2026, 10, 12, 9).toISOString() }
    const into = { ...win(10), start: new Date(2026, 10, 12, 8).toISOString(), end: new Date(2026, 10, 12, 10).toISOString() }
    expect(socLayout([point(10, 0)], [before, into], C).shapes).toHaveLength(1)
  })
})
