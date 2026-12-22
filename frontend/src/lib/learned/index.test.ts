import { describe, expect, it } from 'vitest'
import type { LearnedEntry, LearnedPrice, PricePlanUse } from './types'
import { LEARNED_KINDS, learnedHeadline, learnedStatus, learnedTitle, onPowerText, pricePlanUse } from './index'

const price = (plan: PricePlanUse | undefined, extra: Partial<LearnedPrice> = {}): LearnedPrice =>
  ({ id: 'spot', kind: 'price', zone: 'DE-LU', status: 'fitted', has_weather_model: true, model: null, plan, ...extra })

describe('pricePlanUse', () => {
  it('is used when the plan takes the spot forecast', () => {
    const use = pricePlanUse(price({ state: 'used', outlook: true, reason: null }))
    expect(use).toEqual({ used: true, text: 'Used by the plan, also for its outlook', reason: null })
    expect(learnedStatus(price({ state: 'used', outlook: true }))).toEqual({ cls: 'pill-ok', text: 'Model active' })
  })

  it('is not used, with the reason, when the plan falls back', () => {
    const plan = { state: 'weekly_mean', outlook: false, reason: 'ENTSO-E is not reachable: HTTP 599' }
    const use = pricePlanUse(price(plan))
    expect(use.used).toBe(false)
    expect(use.text).toContain('only the mean of the last week')
    expect(use.reason).toBe('ENTSO-E is not reachable: HTTP 599')
    expect(learnedStatus(price(plan)).cls).toBe('pill-warn')
    expect(pricePlanUse(price({ state: 'not_used', reason: 'too old' }))).toEqual(
      { used: false, text: 'Not used by the plan', reason: 'too old' })
  })

  it('a zone without the weather model uses its weekly mean by design', () => {
    const use = pricePlanUse(price({ state: 'weekly_mean', reason: 'x' }, { has_weather_model: false, status: 'weekly_mean' }))
    expect(use.used).toBe(true)
  })

  it('says nothing before the first plan', () => {
    expect(pricePlanUse(price({ state: 'no_plan' })).used).toBeNull()
    expect(pricePlanUse(price(undefined)).used).toBeNull()
  })
})

describe('onPowerText', () => {
  const base = { id: 'plug_on_power', status: 'learned', kind: 'on_power' as const, settle_min: 2, configured_w: 150, min_on_hours: 2, min_runs: 3 }
  it('the learned value in use', () => {
    const t = onPowerText({ ...base, source: 'learned', power_w: 182, learned_w: 182, low_w: 176, high_w: 189, on_hours: 6.4, runs: 15 })
    expect(t.used).toBe('182 W')
    expect(t.basis).toBe('from 6.4 h on in 15 runs · mostly 176–189 W')
    expect(t.hint).toContain('used instead of this value')
    expect(learnedStatus({ ...base, status: 'learned' })).toEqual({ cls: 'pill-ok', text: 'Learned value in plan' })
  })
  it('the configured value until enough on-time is measured', () => {
    const t = onPowerText({ ...base, source: 'configured', power_w: 150, learned_w: 170, low_w: 170, high_w: 170, on_hours: 1.2, runs: 2 })
    expect(t.used).toBe('150 W')
    expect(t.usedSub).toContain('until 2 h on in 3 runs')
    expect(learnedStatus({ ...base, status: 'collecting', on_hours: 1.2 }).text).toBe('Collecting (1.2 of 2 h on)')
  })
  it('not known yet without a configured value', () => {
    const t = onPowerText({ ...base, configured_w: null, source: 'unknown', power_w: null, learned_w: null })
    expect(t.used).toBe('Not known yet')
    expect(t.configured).toBe('not set')
    expect(learnedStatus({ ...base, status: 'no_model' }).text).toBe('Power not known yet')
  })
})

describe('learnedHeadline', () => {
  const entry = (e: Record<string, unknown>) => e as unknown as LearnedEntry
  it('says how good each kind of model is', () => {
    expect(learnedHeadline(entry({ kind: 'habits', model: { days: 20, weekdays: { 1: { p50_kwh: 8 }, 2: { p50_kwh: 8 },
      3: { p50_kwh: 8 }, 4: { p50_kwh: 8 }, 5: { p50_kwh: 8 } } } }))).toBe('~8 kWh per workday · 20 days')
    expect(learnedHeadline(entry({ kind: 'power_curve', device_kind: 'battery',
      directions: [{ direction: 'charge', tapers: true }, { direction: 'discharge', tapers: true }] })))
      .toBe('slows down charge and discharge')
    expect(learnedHeadline(entry({ kind: 'power_curve', device_kind: 'battery', directions: [] }))).toBe('no slowing down seen')
    expect(learnedHeadline(entry({ kind: 'on_power', learned_w: 182.4, on_hours: 6.4, runs: 15 })))
      .toBe('182 W while on · 6.4 h in 15 runs')
    expect(learnedHeadline(entry({ id: 'x', model: { mode: 'level', mae_kwh: 1.25, level_kwh: { all: 4 } } }))).toBe('±1.3 kWh/day')
    expect(learnedHeadline(entry({ id: 'x', model: null }))).toBe('no model yet')
  })

  it('names each kind of model', () => {
    expect(learnedTitle(entry({ kind: 'efficiency' }))).toBe('Efficiency')
    expect(learnedTitle(entry({ id: 'x' }))).toBe('Consumption forecast')
    expect(LEARNED_KINDS.find(k => k.id === 'price')!.title).toBe('Electricity prices')
  })
})
