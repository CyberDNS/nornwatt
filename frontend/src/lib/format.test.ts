import { describe, expect, it } from 'vitest'
import {
  fmt, fmtAgo, fmtDate, fmtDateTime, fmtDateYear, fmtDayDate, fmtDayDateYear, fmtDayTime, fmtEur, fmtKw, fmtKwh, fmtPct, fmtPower,
  fmtPrice, fmtStamp, fmtTime, fmtWeekday, fmtWeekdayDay, fmtWhen, wrapLines,
} from './format'
import { localDay, plotHour, plotTime, startOfToday } from './plotTime'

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
