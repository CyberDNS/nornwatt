import type { LearnedPowerCurve } from './learned/types'
import { describe, expect, it } from 'vitest'
import { learnedStatus, learnedHeadline } from './learned'
import { curveHeadline, curveSubline, curveTraces, curveWhere, type PowerCurveDirection } from './powerCurve'

const C = { model: 'm', configured: 'c', limited: 'l' }

function direction(limits: (number | null)[], extra: Partial<PowerCurveDirection> = {}): PowerCurveDirection {
  return {
    direction: 'charge', rated_kw: 11, reference_kw: 11, reference_source: 'car', tapers: false,
    learned_any: limits.some(v => v != null),
    bins: limits.map((v, i) => ({
      soc_pct: i * 5 + 2.5, limit_kw: v, learned: v != null,
      limited_minutes: v != null ? 12 : 0, followed_minutes: 30,
    })),
    ...extra,
  }
}

describe('power curve card', () => {
  it('an unlearned car draws its limit as reference and no curve', () => {
    const d = direction(Array(20).fill(null))
    const traces = curveTraces(d, 'vehicle', C)
    expect(traces.map(t => t.name)).toEqual(['Minutes giving less than asked', 'Car limit (configured)'])
    expect(traces[1].y).toEqual([11, 11])
    expect(curveHeadline(d, 'vehicle')).toBe('Nothing learned yet')
    expect(curveSubline(d, 'vehicle')).toBe('car limit 11.0 kW · nothing learned yet')
    expect(curveWhere(d)).toMatch(/^Nothing learned yet/)
  })

  it('a flat learned limit is the curve, below the car limit', () => {
    // tapers as the server says it: 10.4 kW is below 95 % of 11 kW.
    const d = direction([null, null, ...Array(18).fill(10.4)], { tapers: true })
    const traces = curveTraces(d, 'vehicle', C)
    const learned = traces.find(t => t.name === 'Learned')
    expect(learned!.y!.slice(0, 3)).toEqual([null, null, 10.4])   // nothing drawn where not learned
    expect(curveHeadline(d, 'vehicle')).toBe('Takes less than its limit')
    expect(curveSubline(d, 'vehicle')).toBe('car limit 11.0 kW · learned 10.4 kW')
    expect(curveWhere(d)).toBe('Learned from 10 % to 100 % SoC.')
  })

  it('a car without its own limit names the charger limit', () => {
    const d = direction(Array(20).fill(null), { reference_source: 'charger' })
    expect(curveTraces(d, 'vehicle', C)[1].name).toBe('Charger limit (car limit not set)')
    expect(curveSubline(d, 'vehicle')).toBe('charger limit 11.0 kW · nothing learned yet')
  })

  it('a taper shows the range and batteries keep their wording', () => {
    const d = direction([...Array(16).fill(null), 5, 4, 3, 2], { rated_kw: 5, reference_kw: 5, reference_source: 'configured', tapers: true })
    expect(curveHeadline(d, 'battery')).toBe('Slows down')
    expect(curveSubline(d, 'battery')).toBe('max 5.0 kW · learned 2.0–5.0 kW')
    expect(curveTraces(d, 'battery', C)[1].name).toBe('Max power (configured)')
  })

  it('a car that slows down near full says so', () => {
    const d = direction([...Array(16).fill(null), 10.4, 8, 6, 4], { tapers: true })
    expect(curveHeadline(d, 'vehicle')).toBe('Slows down')
  })

  it('the overview line of a car says what it learned', () => {
    const item: LearnedPowerCurve = { id: 'car_power', device_id: 'car', kind: 'power_curve', device_kind: 'vehicle',
      status: 'collecting', in_use: false, min_limited_minutes: 30,
      directions: [direction([null, null, ...Array(18).fill(10.4)])] }
    expect(learnedHeadline(item)).toBe('car limit 11.0 kW · learned 10.4 kW')
    expect(learnedStatus(item).text).toBe('Collecting, nothing learned yet')
  })
})
