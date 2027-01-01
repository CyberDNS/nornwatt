import { afterEach, describe, expect, it } from 'vitest'
import { narrowTicks } from './plotTime'
import { setRegional } from './regional'

const region = (country: string) => setRegional({ country, language: 'en', time_zone: 'Europe/Berlin' })
/** The ticks that name a day, by that day's name. */
const named = (text: string[]) => text.filter(s => s.includes('<br>')).map(s => s.split('<br>')[1])

describe('the ticks of a narrow time axis', () => {
  afterEach(() => setRegional(null))

  it('names each day once, at its first tick and at each midnight, the other ticks with the time alone', () => {
    region('GB')
    const ticks = narrowTicks(['2026-12-31 18:00:00', '2027-01-01 18:00:00'], 300)!
    expect(ticks.tickvals).toEqual(['2026-12-31 18:00:00', '2027-01-01 00:00:00', '2027-01-01 06:00:00',
      '2027-01-01 12:00:00', '2027-01-01 18:00:00'])
    expect(ticks.ticktext).toEqual(['18:00<br>Thu 31/12', '00:00<br>Fri 01/01', '06:00', '12:00', '18:00'])
  })

  it('leaves out the first day where its name would run into the next midnight\'s', () => {
    region('GB')
    // 54 hours on 205 px: 12 hours apart, the first tick 12 hours before midnight.
    const ticks = narrowTicks(['2026-12-31 12:00:00', '2027-01-02 18:00:00'], 205)!
    expect(ticks.ticktext[0]).toBe('12:00')
    expect(named(ticks.ticktext)).toEqual(['Fri 01/01', 'Sat 02/01'])
  })

  it('names the day once within one day', () => {
    region('DE')
    const ticks = narrowTicks(['2027-01-01 08:00:00', '2027-01-01 20:00:00'], 300)!
    expect(ticks.ticktext[0]).toBe('08:00<br>Fri 01.01.')
    expect(named(ticks.ticktext)).toEqual(['Fri 01.01.'])
    expect(ticks.tickvals.length).toBe(7) // every 2 hours
  })

  it('follows a 12-hour region, with ticks wider apart for its longer times', () => {
    region('US')
    const ticks = narrowTicks(['2026-12-31 18:00:00', '2027-01-01 18:00:00'], 300)!
    expect(ticks.ticktext.slice(0, 3)).toEqual(['6:00 PM<br>Thu 12/31', '12:00 AM<br>Fri 01/01', '6:00 AM'])
    // On 220 px 6 hours are too close for "12:00 AM": 12 hours.
    expect(narrowTicks(['2026-12-31 18:00:00', '2027-01-01 18:00:00'], 220)!.tickvals).toEqual(['2027-01-01 00:00:00', '2027-01-01 12:00:00'])
  })

  it('shows days where even 12 hours are too close, and leaves months to Plotly', () => {
    region('GB')
    const week = narrowTicks(['2026-12-28 00:00:00', '2027-01-04 00:00:00'], 205)!
    expect(week.ticktext[0]).toBe('Mon<br>28/12')
    expect(week.tickvals[1]).toBe('2026-12-30 00:00:00') // every other day
    expect(narrowTicks(['2026-01-01', '2027-01-01'], 300)).toBeNull()
    expect(narrowTicks(['2027-01-01', '2027-01-01'], 300)).toBeNull()
  })

  it('puts small unlabelled marks every 3 hours between labels 6 or 12 hours apart, and leaves them out where they would run together', () => {
    region('GB')
    const day = narrowTicks(['2026-12-31 18:00:00', '2027-01-01 18:00:00'], 300)! // labels 6 h apart
    expect(day.minorvals).toEqual(['2026-12-31 21:00:00', '2027-01-01 03:00:00', '2027-01-01 09:00:00', '2027-01-01 15:00:00'])
    // 12 h labels on 220 px (US): marks every 3 h are 27 px apart.
    region('US')
    expect(narrowTicks(['2026-12-31 18:00:00', '2027-01-01 18:00:00'], 220)!.minorvals.length).toBe(7)
    region('GB')
    // Labels closer than 6 h: nothing between them.
    expect(narrowTicks(['2027-01-01 08:00:00', '2027-01-01 20:00:00'], 300)!.minorvals).toEqual([])
    // A week on 205 px: days, and 3 h would be 3 px apart.
    expect(narrowTicks(['2026-12-28 00:00:00', '2027-01-04 00:00:00'], 205)!.minorvals).toEqual([])
    // Just over 3 h = 9 px: 54 h on 160 px → 3 h = 8.9 px: left out.
    expect(narrowTicks(['2026-12-31 12:00:00', '2027-01-02 18:00:00'], 160)!.minorvals).toEqual([])
  })
})
