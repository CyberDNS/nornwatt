import { describe, expect, it } from 'vitest'
import { changeBars, eurTickFormat, figureWords, hourlyFor, LANES, nowLabel, savedWords, splitAtZero } from './index'

describe('the saved figure in words', () => {
  it('reads about even within 10 cents', () => {
    expect(savedWords(0.1)).toEqual({ text: 'about even', tone: 'even' })
    expect(savedWords(-0.1)).toEqual({ text: 'about even', tone: 'even' })
    expect(savedWords(0.11)).toEqual({ text: '+0.11 €', tone: 'gain' })
    expect(savedWords(-0.11)).toEqual({ text: '−0.11 €', tone: 'loss' })
    expect(savedWords(null).text).toBe('—')
  })

  it('shows whole euros on an axis that spans 2 € or more', () => {
    expect(eurTickFormat([0.1, 0.8, 1.9])).toBe('.2f')
    expect(eurTickFormat([-0.6, 1.4])).toBe(',.0f')
    expect(eurTickFormat([0, 12.5, null])).toBe(',.0f')
    expect(eurTickFormat([])).toBe('.2f')
  })
})

describe('the held-for-later lanes', () => {
  it('shows a lane at 0 and the device unit only when asked and alone', () => {
    expect(nowLabel('batteries', [{ id: 'batteries', label: 'B', kwh: [0, 0], plan_kwh: [] }])).toBe('0.0 kWh')
    const heater = { id: 'h', label: 'H', unit: '°C', kwh: [0.5, 2.4], plan_kwh: [], delta: [0.2, 0.8] }
    expect(nowLabel('device', [heater])).toBe('+2.4 kWh · +0.8 °C')
    expect(nowLabel('device', [{ ...heater, delta: undefined }])).toBe('+2.4 kWh')
    expect(nowLabel('device', [heater, { ...heater, id: 'c' }])).toBe('+4.8 kWh')
    expect(nowLabel('car', [{ id: 'c', label: 'C', kwh: [-1.25], plan_kwh: [] }])).toBe('−1.3 kWh')
    expect(Object.keys(LANES)).toEqual(['batteries', 'car', 'device'])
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
