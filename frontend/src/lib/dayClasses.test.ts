import { describe, expect, it } from 'vitest'
import { dayClassRows, dayTypesHeadline, usesDayTypes } from './dayClasses'

const labels = { regular: 'Regular day', home: 'Someone home all day', away: 'Away' }
const evaluated = {
  configured: true, evaluated: true, labels, min_days: 8, used: ['home'], offset_kwh: { home: 0.88 },
  classes: {
    home: { days: 12, needed: 8, used: true, shape: true, reason: null, mae_without: 0.6, mae_with: 0.1 },
    away: { days: 3, needed: 8, used: false, shape: false, reason: 'too_few_days', mae_without: null, mae_with: null },
  },
  regular: { days: 40, mae_without: 0.2, mae_with: 0.05 },
}

describe('day classes', () => {
  it('says why a forecast does not use day types', () => {
    expect(dayTypesHeadline({ configured: false })).toMatch(/not configured/)
    expect(dayTypesHeadline({ configured: true, evaluated: false })).toMatch(/next refit/)
    expect(dayTypesHeadline({ ...evaluated, used: [], classes: { away: evaluated.classes.away } }))
      .toMatch(/too few labelled days/)
    expect(dayTypesHeadline({ ...evaluated, used: [], classes: { home: { reason: 'no_improvement' } } }))
      .toMatch(/do not improve/)
  })

  it('names the classes used with their offset', () => {
    expect(dayTypesHeadline(evaluated)).toBe('Uses day types: Someone home all day (+0.88 kWh/day).')
    expect(usesDayTypes({ day_types: evaluated })).toBe(true)
    expect(usesDayTypes({ day_types: { configured: false, used: [] } })).toBe(false)
  })

  it('lists each class and the regular days', () => {
    const rows = dayClassRows(evaluated)
    expect(rows.map(r => r.result)).toEqual(['Used, with its own hourly shape', 'Too few days: 3 of 8', ''])
    expect(rows[2]).toMatchObject({ cls: 'regular', days: 40, maeWithout: 0.2, maeWith: 0.05 })
    expect(dayClassRows({ configured: true, evaluated: false })).toEqual([])
  })
})
