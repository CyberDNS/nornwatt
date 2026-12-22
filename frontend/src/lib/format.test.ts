import type { RegionalValues } from './regional'
import { afterEach, describe, expect, it } from 'vitest'
import {
  addDays, dayKey, fmt, fmtAgo, fmtClock, fmtConsumption, fmtDate, fmtDateTime, fmtDateYear, fmtDayDate, fmtDayDateYear, fmtDayTime,
  fmtDistance, fmtEur, fmtHhmm, fmtHoursShort, fmtIn, fmtInput, fmtKw, fmtKwh, fmtPct, fmtPower, fmtPrice, fmtSigned, fmtStamp,
  fmtTemp, fmtTime, fmtWeekday, fmtWeekdayDay, fmtWhen, fromShown, parseNumber, startOfDay, toShown, toShownDiff, wrapLines,
} from './format'
import { hoverX, localDay, plotFormat, plotHour, plotlyLocale, plotSeparators, plotTime, startOfToday } from './plotTime'
import { conventionsLocale, fromWall, setRegional } from './regional'

describe('format', () => {
  it('switches from W to kW at 1000 W, keeping the sign', () => {
    expect(fmtPower(850)).toBe('850 W')
    expect(fmtPower(2310)).toBe('2.31 kW')
    expect(fmtPower(-1500)).toBe('-1.50 kW')
    expect(fmtPower(null)).toBe('—')
  })

  it('shows prices in cents', () => {
    expect(fmtPrice(0.284)).toBe('28.40 ct')
    expect(fmtPrice(undefined)).toBe('—')
  })

  it('shows missing numbers as a dash', () => {
    expect(fmt(null)).toBe('—')
    expect(fmt(12.345, 1)).toBe('12.3')
  })

  it('describes the age of a timestamp', () => {
    const now = Date.parse('2026-11-22T12:00:00Z')
    expect(fmtAgo('2026-11-22T11:59:48Z', now)).toBe('12s ago')
    expect(fmtAgo('2026-11-22T11:55:00Z', now)).toBe('5 min ago')
    expect(fmtAgo(null, now)).toBeNull()
  })

  it('wraps tooltip text at spaces', () => {
    expect(wrapLines('Charging from grid at €0.10/kWh for use from 09:00', 25)).toEqual([
      'Charging from grid at',
      '€0.10/kWh for use from',
      '09:00',
    ])
    expect(wrapLines('short')).toEqual(['short'])
    expect(wrapLines(null)).toEqual([])
  })

  it('shows shares, kW, kWh and money', () => {
    expect(fmtPct(0.934)).toBe('93.4 %')
    expect(fmtPct(0.5, 0)).toBe('50 %')
    expect(fmtPct(null)).toBe('—')
    expect(fmtKw(4)).toBe('4.0 kW')
    expect(fmtKw(11.04, 2)).toBe('11.04 kW')
    expect(fmtKw(undefined)).toBe('—')
    expect(fmtKwh(0.836)).toBe('0.84 kWh')
    expect(fmtKwh(12.44)).toBe('12.4 kWh')
    expect(fmtKwh(153.2)).toBe('153 kWh')
    expect(fmtEur(-0.54)).toBe('−0.54 €')
    expect(fmtEur(1.2, true)).toBe('+1.20 €')
    expect(fmtEur(0.004, true)).toBe('0.00 €')
    expect(fmtEur(-0.004)).toBe('0.00 €')
  })

  it('writes dates one way: 24 h, dd.mm., English weekdays', () => {
    const at = new Date(2026, 11, 5, 7, 8)   // a Saturday
    expect(fmtTime(at)).toBe('07:08')
    expect(fmtDate(at)).toBe('05.12.')
    expect(fmtDateYear(at)).toBe('05.12.2026')
    expect(fmtDateTime(at)).toBe('05.12. 07:08')
    expect(fmtStamp(at)).toBe('05.12.2026 07:08')
    expect(fmtWeekday(at)).toBe('Sat')
    expect(fmtWeekday(at, true)).toBe('Saturday')
    expect(fmtDayDate(at)).toBe('Sat 05.12.')
    expect(fmtDayDate(at, true)).toBe('Saturday 05.12.')
    expect(fmtWeekdayDay(at)).toBe('Sat 05.')
    expect(fmtDayDateYear(at)).toBe('Sat 05.12.2026')
    expect(fmtDayTime(at)).toBe('Sat 05.12. 07:08')
  })

  it('names the day of a time that is not today', () => {
    const now = new Date(2026, 11, 5, 12, 0)
    expect(fmtWhen(new Date(2026, 11, 5, 18, 14), now)).toBe('18:14')
    expect(fmtWhen(new Date(2026, 11, 6, 0, 0), now)).toBe('tomorrow 00:00')
    expect(fmtWhen(new Date(2026, 11, 4, 23, 59), now)).toBe('yesterday 23:59')
    expect(fmtWhen(new Date(2026, 11, 7, 9, 5), now)).toBe('Mon 09:05')
  })
})

describe('plotTime', () => {
  it('writes local wall-clock time for Plotly', () => {
    const at = new Date(2026, 6, 3, 14, 30, 59)
    expect(plotTime(at.toISOString())).toBe('2026-07-03 14:30:00')
    expect(plotHour(at.toISOString())).toBe('2026-07-03 14:00:00')
  })

  it('reads a calendar day as local midnight', () => {
    const d = localDay('2026-07-03')
    expect([d.getFullYear(), d.getMonth(), d.getDate(), d.getHours()]).toEqual([2026, 6, 3, 0])
    expect(startOfToday(new Date(2026, 6, 3, 14, 30)).getTime()).toBe(d.getTime())
  })
})

describe('the formatting layer with a region', () => {
  const region = (country: string | null, extra: Partial<RegionalValues> = {}) =>
    setRegional({ country, language: 'en', time_zone: 'Europe/Berlin', ...extra })
  afterEach(() => setRegional(null))

  it('takes the conventions from the region\'s own language', () => {
    expect(conventionsLocale('DE')).toBe('de-DE')
    expect(conventionsLocale('ch')).toBe('de-CH')
    expect(conventionsLocale('GB')).toBe('en-GB')
    expect(conventionsLocale(null)).toBeNull()
    expect(conventionsLocale('XX1')).toBeNull()
  })

  it('writes German numbers with a decimal comma and German grouping', () => {
    region('DE')
    expect(fmt(1234.5, 1)).toBe('1.234,5')
    expect(fmt(-0.04, 1)).toBe('0,0')        // no "-0,0"
    expect(fmt(-0.05, 1)).toBe('-0,1')
    expect(fmt(0.005, 2)).toBe('0,01')
    expect(fmtPower(2310)).toBe('2,31 kW')
    expect(fmtPct(0.934)).toBe('93,4 %')
    expect(fmtKwh(0.836)).toBe('0,84 kWh')
    expect(fmtPrice(0.284)).toBe('28,40 ct')
    expect(fmtSigned(-1.25, 1)).toBe('−1,3')
    expect(fmtSigned(0.04, 1)).toBe('0,0')
    expect(fmtEur(-1234.5)).toBe('−1.234,50 €')
    expect(fmtAgo('2026-11-22T11:50:00Z', Date.parse('2026-11-22T12:00:00Z'))).toBe('10 min ago')
    expect(fmtHoursShort(1.5)).toBe('1,5 h')
  })

  it('writes German, British and US dates and times', () => {
    const at = '2026-11-28T17:05:00Z'   // 18:05 in Berlin, a Saturday
    region('DE')
    expect([fmtDateYear(at), fmtDate(at), fmtTime(at), fmtWeekdayDay(at)]).toEqual(['28.11.2026', '28.11.', '18:05', 'Sat 28.'])
    region('GB')
    expect([fmtDateYear(at), fmtDate(at), fmtTime(at), fmtWeekdayDay(at)]).toEqual(['28/11/2026', '28/11', '18:05', 'Sat 28'])
    expect(fmt(1234.5, 1)).toBe('1,234.5')
    region('US')
    expect([fmtDateYear(at), fmtDayTime(at), fmtClock(0), fmtClock(12, 30), fmtHhmm('08:00')])
      .toEqual(['11/28/2026', 'Sat 11/28 6:05 PM', '12:00 AM', '12:30 PM', '8:00 AM'])
  })

  it('shows times and days in the installation\'s time zone', () => {
    region('DE', { time_zone: 'Europe/Berlin' })
    const now = '2026-11-28T12:00:00Z'
    expect(fmtWhen('2026-11-28T23:30:00Z', now)).toBe('tomorrow 00:30')   // already the 29th in Berlin
    region('DE', { time_zone: 'America/New_York' })
    expect(fmtWhen('2026-11-28T23:30:00Z', now)).toBe('18:30')
    expect(dayKey('2026-11-29T03:00:00Z')).toBe('2026-11-28')
  })

  it('lets an invalid date through as one, without throwing', () => {
    region('DE')
    expect(fmtTime('not a date')).toBe('NaN:NaN')
    expect(plotTime(Number.NaN)).toContain('NaN')
  })

  it('counts a day of the change to summer time as 23 hours', () => {
    region('DE', { time_zone: 'Europe/Berlin' })
    const start = startOfDay('2026-03-29T12:00:00Z')
    expect(start.toISOString()).toBe('2026-03-28T23:00:00.000Z')
    expect(addDays(start, 1).toISOString()).toBe('2026-03-29T22:00:00.000Z')
    expect(fmtTime('2026-03-29T00:59:00Z')).toBe('01:59')
    expect(fmtTime('2026-03-29T01:00:00Z')).toBe('03:00')
    expect(plotTime('2026-03-29T01:30:00Z')).toBe('2026-03-29 03:30:00')
    expect(localDay('2026-10-25').toISOString()).toBe('2026-10-24T22:00:00.000Z')
    expect(fromWall(2026, 3, 29, 2, 30).toISOString()).toBe('2026-03-29T01:30:00.000Z')   // in the gap: after it
  })

  it('converts distances and temperatures for an imperial installation, both ways', () => {
    region('GB', { distance_unit: 'mi', temperature_unit: '°F' })
    expect(fmtDistance(160.9344)).toBe('100 mi')
    expect(fmtTemp(20)).toBe('68.0 °F')
    expect(fmtTemp(-40)).toBe('-40.0 °F')
    expect(fmtConsumption(20)).toBe('32.2 kWh/100 mi')
    expect(fmtIn(18.5, '°C')).toBe('65.3 °F')
    expect(fmtIn(55, '%RH', 0)).toBe('55 %RH')                 // another unit is shown as it is
    expect(toShownDiff('°C', 1)).toBeCloseTo(1.8)
    for (const [q, v] of [['distance', 236.5], ['temperature', 65.3], ['temperatureDelta', 0.4], ['consumption', 29.8]] as const) {
      expect(toShown(q, fromShown(q, v))).toBeCloseTo(v, 9)
    }
    region('GB')
    expect(fmtDistance(380)).toBe('380 km')
    expect(fmtTemp(20)).toBe('20.0 °C')
  })

  it('reads either decimal separator', () => {
    region('DE')
    expect(parseNumber('2,5')).toBe(2.5)
    expect(parseNumber('2.5')).toBe(2.5)
    expect(parseNumber('1.234,5')).toBe(1234.5)
    expect(parseNumber('1,234.5')).toBe(1234.5)
    expect(parseNumber('1.234.567')).toBe(1234567)
    expect(parseNumber("1'234.5")).toBe(1234.5)
    expect(parseNumber('−3,5')).toBe(-3.5)
    expect(parseNumber(',5')).toBe(0.5)
    expect(parseNumber('')).toBeNull()
    expect(parseNumber('abc')).toBeNull()
    expect(parseNumber('1,2,3.4.5')).toBeNull()
    expect(parseNumber('2,5 kW')).toBeNull()
    expect(fmtInput(2.5)).toBe('2,5')
    expect(fmtInput(1234.5)).toBe('1234,5')
  })

  it('gives the charts the region\'s separators and date patterns', () => {
    region('DE')
    expect(plotSeparators()).toBe(',.')
    expect([plotFormat('dayDate'), plotFormat('time'), plotFormat('dateYear')]).toEqual(['%a %d.%m.', '%H:%M', '%d.%m.%Y'])
    region('US')
    expect([plotFormat('dayDate'), plotFormat('time'), plotFormat('hour')]).toEqual(['%a %m/%d', '%-I:%M %p', '%-I %p'])
    expect(hoverX('dayTime')).toBe('%{x|%a %-I:%M %p}')
    expect(plotlyLocale().format.decimal).toBe('.')
    setRegional(null)
    expect([plotSeparators(), plotFormat('dayDateTime')]).toEqual(['.,', '%a %d.%m. %H:%M'])
  })
})
