import { describe, expect, it } from 'vitest'
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
import { changeBars, figureWords, hourlyFor, LANES, nowLabel, openWords, savedWords, sinceWords, splitAtZero } from './index'
import { moneyTickFormat } from '../money'
=======
import { changeBars, eurTickFormat, figureWords, hourlyFor, LANES, nowLabel, openWords, savedWords, sinceWords, splitAtZero, windowName, windowTitle } from './index'
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe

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
    expect(Object.values(LANES).every(l => l.info.startsWith('Money'))).toBe(true)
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
