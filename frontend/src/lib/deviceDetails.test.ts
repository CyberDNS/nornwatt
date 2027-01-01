import { describe, expect, it } from 'vitest'
import type { ExecutionSlot, PlanStep } from '../api'
import { detailsLink, followSummary, learnedRedirect, learningLine, reasonLead, reasonSpans } from './deviceDetails'

const NOW = new Date('2026-12-08T12:00:00Z')
const at = (q: number) => new Date(NOW.getTime() + q * 15 * 60_000).toISOString()
const step = (q: number, mode: string, reason: string | null): PlanStep => ({ ts: at(q), mode, planned_kw: 0, reason })

describe('why, slot by slot', () => {
  it('shows one slot as one row', () => {
    const spans = reasonSpans([step(0, 'idle', 'Holding the charge')], NOW)
    expect(spans).toHaveLength(1)
    expect(spans[0]).toMatchObject({ mode: 'idle', reason: 'Holding the charge', slots: 1 })
    expect(spans[0].to.toISOString()).toBe(at(1))
  })

  it('joins two slots with the same reason, also when only its figures differ', () => {
    const spans = reasonSpans([
      step(0, 'idle', 'Worth €0.54/kWh, discharging saves €0.42'),
      step(1, 'idle', 'Worth €0.54/kWh, discharging saves €0.47'),
    ], NOW)
    expect(spans).toHaveLength(1)
    expect(spans[0]).toMatchObject({ slots: 2, reason: 'Worth €0.54/kWh, discharging saves €0.42' })
    expect([spans[0].from.toISOString(), spans[0].to.toISOString()]).toEqual([at(0), at(2)])
  })

  it('starts a new row when the reason changes at the last slot', () => {
    const spans = reasonSpans([
      step(0, 'idle', 'Holding the charge'),
      step(1, 'idle', 'Holding the charge'),
      step(2, 'discharge', 'Covering the evening peak'),
    ], NOW)
    expect(spans.map(s => [s.mode, s.slots])).toEqual([['idle', 2], ['discharge', 1]])
  })

  it('leaves out the slots that are over', () => {
    const spans = reasonSpans([step(-2, 'idle', 'Past'), step(-1, 'idle', 'Now'), step(0, 'idle', 'Next')], new Date(Date.parse(at(-1)) + 60_000))
    expect(spans.map(s => s.reason)).toEqual(['Now', 'Next'])
  })
})

const slot = (planned: number | null, measured: number | null, observed = false): ExecutionSlot => ({
  slot_start: at(0), device_id: 'bat', seconds: 900, mode: 'charge_from_grid',
  planned_w: planned, setpoint_w: planned, measured_w: measured, plan_created_at: null, observed,
})

describe('how closely it followed the plan', () => {
  it('says that nothing was recorded without slots', () => {
    expect(followSummary([])).toBe('No data yet')
    expect(followSummary([slot(null, 500)])).toBe('No data yet')
  })

  it('says that a device only watched had no plan to follow', () => {
    expect(followSummary([slot(1000, 0, true), slot(2000, 0, true)])).toBe('Only watched')
  })

  it('says every slot for a perfect match', () => {
    expect(followSummary([slot(3000, 3000), slot(-1500, -1500)])).toBe('All 2')
  })

  it('counts a slot just outside the tolerance as not followed, one at it as followed', () => {
    // 200 W off at 1 kW is within, 201 W is not; at 5 kW 10 % (500 W) is allowed.
    expect(followSummary([slot(1000, 1200), slot(1000, 1201), slot(5000, 4500)]))
      .toBe('2 / 3')
  })

  it('leaves the watched slots out of the count', () => {
    expect(followSummary([slot(1000, 1000), slot(1000, 0, true)])).toBe('All 1')
  })
})

describe('links to the details page', () => {
  it('rewrites an old link to the learned section of a device or a car', () => {
    expect(learnedRedirect('/devices/sma_battery', '#learned')).toBe('/learning/devices/sma_battery')
    expect(learnedRedirect('/cars/my%20car', '#learned')).toBe(detailsLink('my car'))
    expect(detailsLink('my car')).toBe('/learning/devices/my%20car')
  })

  it('leaves other sections and pages alone', () => {
    expect(learnedRedirect('/devices/sma_battery', '#saved')).toBeNull()
    expect(learnedRedirect('/devices/sma_battery', '')).toBeNull()
    expect(learnedRedirect('/batteries', '#learned')).toBeNull()
  })
})

describe('the learning status on a device page', () => {
  it('is none without models, and in use when one model is', () => {
    expect(learningLine([])).toBeNull()
    expect(learningLine([
      { id: 'a_forecast', status: 'fallback' } as never,
      { id: 'b_forecast', status: 'fitted', model: { level_kwh: { all: 3 } } } as never,
    ])).toBe('Learned, in use')
    expect(learningLine([{ id: 'efficiency:b', kind: 'efficiency', status: 'collecting' } as never])).toBe('Still learning')
  })
})

describe('the short form of a reason', () => {
  it('ends at a colon or a semicolon followed by a space', () => {
    expect(reasonLead('Charging from grid at €0.21/kWh: among the cheapest slots.')).toEqual({ text: 'Charging from grid at €0.21/kWh', cut: true })
    expect(reasonLead('Discharging instead of buying grid energy at €0.34/kWh; worth €0.20/kWh stored.'))
      .toEqual({ text: 'Discharging instead of buying grid energy at €0.34/kWh', cut: true })
  })
  it('does not end at the colon of a time', () => {
    expect(reasonLead('Holding the charge for use from tomorrow 17:00: it is worth €0.30/kWh stored.'))
      .toEqual({ text: 'Holding the charge for use from tomorrow 17:00', cut: true })
  })
  it('skips a first part that only names the state', () => {
    expect(reasonLead('Idle: battery full (95%), stored energy used from 18:00.')).toEqual({ text: 'Battery full (95%)', cut: true })
    expect(reasonLead('Off: predicted 24.1°C stays within 22–26 °C.')).toEqual({ text: 'Predicted 24.1°C stays within 22–26 °C', cut: true })
  })
  it('shows a reason without a first part whole', () => {
    expect(reasonLead('Charging from PV surplus towards 80% by Thu 07:00.')).toEqual({ text: 'Charging from PV surplus towards 80% by Thu 07:00.', cut: false })
    expect(reasonLead('')).toEqual({ text: '', cut: false })
    expect(reasonLead(null)).toEqual({ text: '', cut: false })
  })
})
