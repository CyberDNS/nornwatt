import { describe, expect, it } from 'vitest'
import { learnedStatus, pricePlanUse } from './learned'

const price = (plan: unknown, extra: Record<string, unknown> = {}) =>
  ({ kind: 'price', status: 'fitted', has_weather_model: true, plan, ...extra })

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
