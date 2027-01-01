import { describe, expect, it } from 'vitest'
import { changeBars, figureWords, heldAmountWords, heldWords, isMeasured, hourlyFor, LANES, measuredWords, nowLabel, openWords, savedWords, sinceWords, splitAtZero, waitWords, windowName, windowTitle } from './index'
import { fmtDateTime } from '../format'
import { moneyTickFormat } from '../money'

describe('the saved figure in words', () => {
  it('reads about even within 10 cents', () => {
    expect(savedWords(0.1)).toEqual({ text: 'about even', tone: 'even' })
    expect(savedWords(-0.1)).toEqual({ text: 'about even', tone: 'even' })
    expect(savedWords(0.11)).toEqual({ text: '+0.11 €', tone: 'gain' })
    expect(savedWords(-0.11)).toEqual({ text: '−0.11 €', tone: 'loss' })
    expect(savedWords(null).text).toBe('—')
  })

  it('shows whole euros on an axis that spans 2 € or more', () => {
    expect(moneyTickFormat([0.1, 0.8, 1.9])).toBe('.2f')
    expect(moneyTickFormat([-0.6, 1.4])).toBe(',.0f')
    expect(moneyTickFormat([0, 12.5, null])).toBe(',.0f')
    expect(moneyTickFormat([])).toBe('.2f')
  })
})

describe('the held-for-later lanes', () => {
  it('show the money open at now, also when nothing is', () => {
    expect(nowLabel({ kind: 'batteries', open: [0, 0], series: [] })).toBe('0.00 €')
    expect(nowLabel({ kind: 'car', open: [0.4, 1.204], series: [] })).toBe('+1.20 €')
    expect(nowLabel({ kind: 'device', open: [-0.025], series: [] })).toBe('−0.03 €')
    expect(Object.keys(LANES)).toEqual(['batteries', 'car', 'device'])
    // One rule for all three lanes, the same first sentence.
    expect(Object.values(LANES).every(l => l.info.startsWith('What one house has already paid for energy it still holds beyond the other house'))).toBe(true)
  })

  it('say in the crosshair who paid first, the kWh, the unit and since when', () => {
    const now = new Date(2026, 11, 16, 15, 0)
    const since = new Date(2026, 11, 16, 13, 15).toISOString()
    const car = { id: 'ev1', label: 'Car', open: [0, 1.2], kwh: [0, 6], since: [null, since] }
    expect(openWords(car, 1, 'Car', now)).toBe('Car 1.20 € paid ahead · +6.0 kWh · since 13:15')
    expect(openWords(car, 0, 'Car', now)).toBe('Car nothing open')
    const cooler = { id: 'c', label: 'Cooler', unit: '°C', open: [-0.025], kwh: [-0.065], delta: [0.24], since: [null] }
    expect(openWords(cooler, 0, 'Cooler', now)).toBe('Cooler 0.03 € paid ahead without Nornwatt · −0.1 kWh · +0.2 °C')
    // Just above and below "nothing open" (half a cent).
    expect(openWords({ ...car, open: [0.005], kwh: [0] }, 0, 'Car', now)).toMatch(/paid ahead/)
    expect(openWords({ ...car, open: [0.004], kwh: [0.004] }, 0, 'Car', now)).toBe('Car nothing open')
  })

  it('are the same words for every step when made once for a whole series', () => {
    const now = new Date(2026, 11, 16, 15, 0)
    const since = new Date(2026, 11, 14, 22, 5).toISOString()
    const car = { id: 'ev1', label: 'Car', open: [0, 1.2, -0.4, 1.2], kwh: [0, 6, -2, 6], since: [null, since, since, null] }
    const words = heldWords(car, 'Car', now)
    expect([0, 1, 2, 3].map(words)).toEqual([0, 1, 2, 3].map(k => openWords(car, k, 'Car', now)))
    expect(words(2)).toBe('Car 0.40 € paid ahead without Nornwatt · −2.0 kWh · since Mon 22:05')
  })

  it('name the day when the money has been open since before today', () => {
    const now = new Date(2026, 11, 16, 15, 0)
    expect(sinceWords(new Date(2026, 11, 14, 22, 5).toISOString(), now)).toBe('since Mon 22:05')
    expect(sinceWords(null, now)).toBe('')
  })
})

describe('the change bars', () => {
  const at = (d: number, h: number, m = 0) => new Date(2026, 11, d, h, m).toISOString()
  const t = [at(10, 0), at(10, 0, 15), at(10, 12), at(10, 23, 45), at(11, 0), at(11, 6)]
  const saved = [0, 0.1, 0.5, 0.4, 0.9, 1.2]

  it('are per day, add up to the line and mark the plan', () => {
    const bars = changeBars(t, saved, [at(11, 12), at(12, 3)], [1.5, 1.0])
    expect(bars.map(b => [b.start.getDate(), Math.round(b.change * 100) / 100, b.plan])).toEqual([
      [10, 0.9, false], [11, 0.6, true], [12, -0.5, true]])
    expect(bars.reduce((a, b) => a + b.change, 0)).toBeCloseTo(1.0)
  })

  it('are per hour when the span shown is two days or less', () => {
    expect(hourlyFor(2 * 86_400_000)).toBe(true)
    expect(hourlyFor(3 * 86_400_000)).toBe(false)
    const bars = changeBars(t, saved, [], [], true)
    expect(bars.map(b => b.start.getHours())).toEqual([0, 11, 23, 5])
    expect(bars.reduce((a, b) => a + b.change, 0)).toBeCloseTo(1.2)
  })

  it('split the line at zero', () => {
    expect(splitAtZero([0, 10, 20], [1, -1, -2])).toEqual({
      x: [0, 5, 10, 20], above: [1, 0, null, null], below: [null, 0, -1, -2] })
  })
})

describe('a figure in a table cell or a row of figures', () => {
  it('shows the amount, not a phrase, within 10 cents', () => {
    expect(figureWords(0.04)).toEqual({ text: '0.04 €', tone: 'even' })
    expect(figureWords(-0.1).tone).toBe('even')
    expect(figureWords(1.234)).toEqual(savedWords(1.234))
    expect(figureWords(null).text).toBe('—')
  })
})

describe('the windows', () => {
  it('name today and the last days, also as a heading', () => {
    expect([windowName(1), windowName(3)]).toEqual(['today', '3 days'])
    expect([windowTitle(1), windowTitle(7)]).toEqual(['Today', 'Last 7 days'])
  })
})

describe('a saved figure with its measurement state', () => {
  const since = '2026-12-31T13:45:00Z'
  it('says nothing is measured instead of about even', () => {
    expect(measuredWords(null, 'not_measured')).toEqual({ text: 'Not measured yet', tone: null, hint: null })
    expect(measuredWords(0, 'not_measured').text).toBe('Not measured yet')
  })
  it('says since when it measures in the first day', () => {
    expect(measuredWords(0, 'measuring', since).text).toBe(`Measuring since ${fmtDateTime(since)}`)
  })
  it('reads as before once measured: about even at exactly 0 and within the margin, else the amount', () => {
    expect(measuredWords(0, 'measured', since)).toEqual({ text: 'about even', tone: 'even', hint: null })
    expect(measuredWords(0.1, 'measured').text).toBe('about even')
    expect(measuredWords(0.11, 'measured').text).toBe('+0.11 €')
    expect(measuredWords(-0.11, undefined).text).toBe('−0.11 €')
  })
  it('puts the words behind an i in a narrow column', () => {
    expect(measuredWords(null, 'not_measured', null, true)).toEqual({ text: '—', tone: null, hint: 'Not measured yet' })
    expect(measuredWords(0.04, 'measured', since, true)).toEqual({ text: '0.04 €', tone: 'even', hint: null })
  })
  it('gives one line for the windows only while none is measured and all say the same', () => {
    const wait = { saved: 0, state: 'measuring' as const, since }
    expect(waitWords([wait, wait, wait])).toBe(`Measuring since ${fmtDateTime(since)}`)
    expect(waitWords([{ saved: null, state: 'not_measured' }, wait])).toBeNull()
    expect(waitWords([wait, { saved: 0, state: 'measured' }])).toBeNull()
    expect(waitWords([])).toBeNull()
  })
})

describe('heldAmountWords', () => {
  const since = '2026-12-31T14:45:00Z'
  it('is a dash with the reason until measured', () => {
    expect(heldAmountWords(0, 'not_measured')).toEqual({ text: '—', hint: 'Not measured yet' })
    expect(heldAmountWords(1.2, 'measuring', since).text).toBe('—')
    expect(heldAmountWords(1.2, 'measuring', since).hint).toContain('Measuring since')
  })
  it('is the amount once measured, a real zero included', () => {
    expect(heldAmountWords(0, 'measured').hint).toBeNull()
    expect(heldAmountWords(0, 'measured').text).toMatch(/0[.,]00/)
    expect(heldAmountWords(0.77, 'measured').text).toMatch(/0[.,]77/)
    expect(heldAmountWords(null, 'measured').text).toBe('—')
  })
  it('knows what is measured', () => {
    expect([isMeasured('not_measured'), isMeasured('measuring'), isMeasured('measured')]).toEqual([false, false, true])
  })
})
