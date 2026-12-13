import { describe, expect, it } from 'vitest'
import type { Figure } from './index'
import { causeLine, changeBars, eurTickFormat, heldLine, hourlyFor, LANES, nowLabel, savedWords, sentence, splitAtZero } from './index'

const fig = (saved: number, extra: Partial<Figure> = {}): Figure => ({
  days: 7, start: '', saved, booked: saved, expected_change: 0, expected: 0,
  held_kwh: { batteries: 3.2, car: 1.0 }, by_group: {}, ...extra,
})

describe('the saved figure in words', () => {
  it('reads about even within 10 cents', () => {
    expect(savedWords(0.1)).toEqual({ text: 'about even', tone: 'even' })
    expect(savedWords(-0.1)).toEqual({ text: 'about even', tone: 'even' })
    expect(savedWords(0.11)).toEqual({ text: '+0.11 €', tone: 'gain' })
    expect(savedWords(-0.11)).toEqual({ text: '−0.11 €', tone: 'loss' })
    expect(savedWords(null).text).toBe('—')
  })

  const groups = [
    { id: 'batteries', kind: 'batteries', label: 'Batteries' },
    { id: 'cp', kind: 'car', label: 'Family car' },
    { id: 'aq', kind: 'device', label: 'Aquarium' },
  ]
  const held = { batteries: { kwh: 6.04, expected: 1 }, cp: { kwh: -0.42, expected: -0.1 }, aq: { kwh: 0.03, expected: 0 } }

  it('says ahead, behind or about even and what is held', () => {
    expect(sentence(fig(3.2, { held_by_group: held }), groups))
      .toBe('Ahead by 3.20 € over the last 7 days. Held for later: 6.0 kWh in the batteries · 0.4 kWh behind for Family car.')
    expect(sentence(fig(-1.5, { days: 3 }))).toBe('Behind by 1.50 € over the last 3 days.')
    expect(sentence(fig(0.04, { held_by_group: {} }))).toBe('About even over the last 7 days.')
    expect(sentence(fig(0.5, { days: 1 }))).toBe('Ahead by 0.50 € today.')
  })

  it('names what is held per group and never nets one against another', () => {
    expect(heldLine(fig(1, { held_by_group: held }), groups)).toBe('6.0 kWh in the batteries · 0.4 kWh behind for Family car')
    expect(heldLine(fig(1, { held_by_group: { batteries: { kwh: -1.2, expected: 0 }, aq: { kwh: 0.36, expected: 0 } } }), groups))
      .toBe('1.2 kWh less in the batteries · 0.4 kWh ahead for Aquarium')
    // About nothing anywhere: no line at all.
    expect(heldLine(fig(1, { held_by_group: { batteries: { kwh: 0.04, expected: 0 }, cp: { kwh: 0.04, expected: 0 } } }), groups)).toBeNull()
    expect(heldLine(null)).toBeNull()
  })

  it('shows whole euros on an axis that spans 2 € or more', () => {
    expect(eurTickFormat([0.1, 0.8, 1.9])).toBe('.2f')
    expect(eurTickFormat([-0.6, 1.4])).toBe(',.0f')
    expect(eurTickFormat([0, 12.5, null])).toBe(',.0f')
    expect(eurTickFormat([])).toBe('.2f')
  })

  it('names the largest negative share of a loss', () => {
    const labels = { batteries: 'the batteries', cp: 'Car' }
    expect(causeLine(fig(-2, { by_group: { batteries: -1.6, cp: -0.4, hp: 0.2 } }), labels))
      .toBe('Mostly from the batteries: −1.60 €.')
    expect(causeLine(fig(-0.5, { by_group: { power_charges: -0.5 } }), labels)).toBe('Mostly from Power charges: −0.50 €.')
    expect(causeLine(fig(-0.05, { by_group: { batteries: -0.05 } }), labels)).toBeNull()  // about even
    expect(causeLine(fig(1, { by_group: { batteries: -0.5 } }), labels)).toBeNull()      // ahead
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
