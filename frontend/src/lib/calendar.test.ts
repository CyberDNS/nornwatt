import { describe, expect, it } from 'vitest'
import { addDays, dayTypeSource, mondayOf, rangeOf } from './calendar'

describe('calendar dates', () => {
  it('moves over month and year ends and summer time', () => {
    expect(addDays('2026-12-31', 1)).toBe('2027-01-01')
    expect(addDays('2027-03-28', -1)).toBe('2027-03-27')
    expect(addDays('2027-03-01', -1)).toBe('2027-02-28')
  })
  it('finds the Monday of a week', () => {
    expect(mondayOf('2026-12-20')).toBe('2026-12-14')   // a Sunday
    expect(mondayOf('2026-12-21')).toBe('2026-12-21')   // a Monday
    expect(mondayOf('2027-01-01')).toBe('2026-12-28')
  })
  it('lists a range with both ends', () => {
    expect(rangeOf('2026-12-30', '2027-01-02')).toEqual(['2026-12-30', '2026-12-31', '2027-01-01', '2027-01-02'])
    expect(rangeOf('2026-12-30', '2026-12-30')).toEqual(['2026-12-30'])
    expect(rangeOf('2026-12-31', '2026-12-30')).toEqual([])
  })
  it('names where a day type came from, an unknown source as it is', () => {
    expect(dayTypeSource('manual')).toBe('entered by hand')
    expect(dayTypeSource('named')).toBe('assigned to this car')
    expect(dayTypeSource('other')).toBe('other')
    expect(dayTypeSource(null)).toBe('')
  })
})
