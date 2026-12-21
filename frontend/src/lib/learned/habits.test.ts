import { describe, expect, it } from 'vitest'
import { anyBorrowed, dayTypeRows, habitTraces, quantileText, weekdayRows } from './habits'
import { C } from './testColours'
import type { HabitDay, HabitsModel } from './types'

const model = (extra: Partial<HabitsModel> = {}): HabitsModel => ({ days: 20, confident: true, ...extra })
const day = (n: number, extra: Partial<HabitDay> = {}): HabitDay =>
  ({ day: `2026-11-${String(n).padStart(2, '0')}`, kwh: 8, source: 'soc', ...extra })

describe('weekdayRows', () => {
  it('has Monday to Sunday, also for the days nothing is learned for', () => {
    const rows = weekdayRows(model({ weekdays: { 2: { p50_kwh: 7 } } }))
    expect(rows.map(r => r.wd)).toEqual([1, 2, 3, 4, 5, 6, 7])
    expect(rows[1]).toEqual({ name: 'Tuesday', p50_kwh: 7, wd: 2 })
    expect(rows[6]).toEqual({ name: 'Sunday', wd: 7 })
    expect(weekdayRows(null)).toHaveLength(7)
  })
})

describe('dayTypeRows', () => {
  it('lists a learned type over all its days, then its weekdays', () => {
    const rows = dayTypeRows(model({
      types: { home_office: { p50_kwh: 3, days: 6 } },
      by_type: { home_office: { 5: { p50_kwh: 4, days: 3 } } },
    }), [])
    expect(rows.map(r => [r.key, r.type, r.weekday, r.wd])).toEqual([
      ['home_office', 'Home office', 'All days', 0],
      ['home_office-5', '', 'Friday', 5],
    ])
  })

  it('says what applies to a type with too few days', () => {
    const days = [day(1, { day_type: 'working_away' }), day(2, { day_type: 'day_off' }), day(3, { day_type: 'day_off' })]
    const rows = dayTypeRows(model(), days)
    expect(rows.map(r => [r.type, r.days, r.note])).toEqual([
      ['Working day', 1, 'too few days: the weekday model'],
      ['Day off', 2, 'too few days: no trip expected'],
    ])
  })

  it('never learns from days away, and leaves out types without days', () => {
    const rows = dayTypeRows(model({ types: { away: { p50_kwh: 0 } } }), [day(1, { day_type: 'journey' })])
    expect(rows.map(r => [r.type, r.note])).toEqual([
      ['Away', 'not learned from (no normal day)'],
      ['Journey', 'not learned from (no normal day)'],
    ])
    expect(dayTypeRows(null, [day(1)])).toEqual([])
  })
})

describe('anyBorrowed', () => {
  it('is true only when a row names where a value came from', () => {
    expect(anyBorrowed([{ origin: {} }, {}])).toBe(false)
    expect(anyBorrowed([{}, { origin: { departure: 'kind' } }])).toBe(true)
  })
})

describe('quantileText', () => {
  it('falls back to the busier day', () => {
    expect(quantileText(95)).toBe('almost every day (P95)')
    expect(quantileText(undefined)).toBe('a busier day (P80)')
    expect(quantileText(70)).toBe('a busier day (P80)')
  })
})

describe('habitTraces', () => {
  it('draws nothing without a complete day', () => {
    expect(habitTraces([day(1, { kwh: null })], C)).toEqual([])
  })

  it('groups the days by source; a long trip or an excluded day is in its own group', () => {
    const traces = habitTraces([
      day(1), day(2, { source: 'odometer', km: 42.4 }),
      day(3, { outlier: true, excluded: true }), day(4, { excluded: true }),
    ], C)
    expect(traces.map(t => [t.name, t.x])).toEqual([
      ['From the SoC', ['2026-11-01']],
      ['From the odometer', ['2026-11-02']],
      ['Long trip (left out)', ['2026-11-03']],
      ['Excluded', ['2026-11-04']],
    ])
    expect(traces[1].customdata).toEqual([' · 42 km'])
    expect(traces[0].customdata).toEqual([''])
  })
})
