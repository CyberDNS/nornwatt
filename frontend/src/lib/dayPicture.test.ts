import { describe, expect, it } from 'vitest'
import { aboveLine, atWords, blocks, cheapLimit, foldRows, gridLine, kwText, nextWords, niceTicks, pillLeft, placeLabels, priceTicks, runsOf, stepAt, stepsOf, tickDecimals } from './dayPicture'
import { windowFrom } from './dayThreads'

const T0 = Date.UTC(2026, 5, 1, 10, 0)
const H = 3_600_000
const Q = 15 * 60_000
const iso = (ms: number) => new Date(ms).toISOString()
const w = windowFrom(T0)
const steps = (kw: number[], from = T0, len = H) => kw.map((v, i) => ({ at: from + i * len, end: from + (i + 1) * len, v }))
const when = (ms: number) => `${(ms - T0) / H}h`

describe('the steps of timeline rows', () => {
  it('runs each row until the next one, an outlook row for its hours, and clips to the window', () => {
    const rows = [
      { t: iso(T0 - Q), v: 1 }, { t: iso(T0), v: 2 }, { t: iso(T0 + Q), v: null },
      { t: iso(T0 + 20 * H), v: 3, hours: 6 },
    ]
    const s = stepsOf(rows, w, r => r.v)
    expect(s).toEqual([{ at: T0, end: T0 + Q, v: 2 }, { at: T0 + 20 * H, end: T0 + 24 * H, v: 3 }])
    expect(stepAt(s, T0 + 21 * H)?.v).toBe(3)
    expect(stepAt(s, T0 + 24 * H)).toBeNull()
  })
})

describe('the scales', () => {
  it('has round ticks holding both ends, and zero for a negative price', () => {
    expect(niceTicks(0, 3.6, 4)).toEqual([0, 1, 2, 3, 4])
    expect(niceTicks(-5, 38, 3)).toEqual([-20, 0, 20, 40])
    expect(niceTicks(2, 2)).toEqual([2, 2.5, 3])
  })

  it('fits a price scale to the prices with about three to six round numbers', () => {
    expect(priceTicks(27.7, 38.8)).toEqual([25, 30, 35, 40])
    expect(priceTicks(10, 32)).toEqual([10, 15, 20, 25, 30, 35])   // 22 apart: still steps of 5
    expect(priceTicks(10, 36)).toEqual([10, 20, 30, 40])           // wider: steps of 10
    expect(priceTicks(30, 32)).toEqual([30, 30.5, 31, 31.5, 32])   // small range
    expect(priceTicks(-5, 60)).toEqual([-20, 0, 20, 40, 60])       // large range, zero kept
    expect(priceTicks(-3, 0)).toEqual([-3, -2, -1, 0])             // all negative: zero at the top
    expect(priceTicks(1.2, 3.4)).toEqual([1, 1.5, 2, 2.5, 3, 3.5]) // major units
    const flat = priceTicks(30, 30)
    expect(flat[0]).toBeLessThan(30)
    expect(flat[flat.length - 1]).toBeGreaterThan(30)
  })

  it('writes scale numbers with the decimals their step needs', () => {
    expect(tickDecimals([25, 30, 35, 40])).toBe(0)
    expect(tickDecimals([1, 1.5, 2])).toBe(1)
    expect(tickDecimals([0, 0.02, 0.04])).toBe(2)
    expect(tickDecimals([5])).toBe(0)
  })

  it('marks the cheapest quarter of the time, none when the price does not change', () => {
    expect(cheapLimit(steps([30, 20, 10, 25]))).toBe(10)
    expect(cheapLimit(steps([30, 30, 30, 30]))).toBeNull()
    expect(cheapLimit([])).toBeNull()
  })
})

describe('the device blocks', () => {
  it('has one block per run of a direction, at least 30 % high', () => {
    const b = blocks(steps([0, 2, 4, -1, 0.02]), ms => (ms - T0) / H * 10, 40, 26, 20)
    expect(b.map(x => [x.up, x.peak])).toEqual([[true, 4], [false, 1]])
    expect(b[0].d).toContain('L10 23.1L20 23.1')
    expect(runsOf(steps([1, 0, 1]), s => s.v > 0)).toHaveLength(2)
  })

  it('puts a value on a charge and on a long discharge, each on its own side', () => {
    // 1 h of 2 kW, 1 h of nothing, 1 h of 0.08 kW, 1 h of nothing, 5 h of -0.9 kW; 10 px per hour
    const st = [...steps([2, 0, 0.08, 0]), ...steps([-0.9, -0.9, -0.9, -0.9, -0.9], T0 + 4 * H)]
    const x = (ms: number) => (ms - T0) / H * 10
    const bl = blocks(st, x, 40, 26, 20)
    const l = placeLabels(bl, x, 200)
    expect(l.map(v => [v.up, v.text])).toEqual([[true, '2.0 kW'], [false, '900 W']])
  })

  it('drops a block that is too small, and one whose value would touch a larger one', () => {
    const x = (ms: number) => (ms - T0) / H * 40 // 40 px per hour
    const mk = (kw: number[]) => blocks(steps(kw.flatMap(v => [v, 0])), x, 40, 26, 20)
    // the second block holds 10 % of the first: kept; just under 10 %: dropped
    expect(placeLabels(mk([10, 1]), x, 800, 10, 0.1, 4, Infinity)).toHaveLength(2)
    expect(placeLabels(mk([10, 0.99]), x, 800, 10, 0.1, 4, Infinity)).toHaveLength(1)
    // narrower than minPx: dropped; as wide: kept
    expect(placeLabels(mk([2, 2]), x, 800, 40.5)).toHaveLength(0)
    expect(placeLabels(mk([2, 2]), x, 800, 40)).toHaveLength(2)
    // labels 45.6 px wide (+4 gap) do not touch at 49.8 px between centres, but do at 49.4 px
    expect(placeLabels(mk([2, 2]), x, 800)).toHaveLength(2)
    const near = (ms: number) => (ms - T0) / H * 24.7
    expect(placeLabels(mk([0, 2, 2]), near, 800, 10)).toHaveLength(1)
    const edge = (ms: number) => (ms - T0) / H * 24.9
    expect(placeLabels(mk([0, 2, 2]), edge, 800, 10)).toHaveLength(2)
  })

  it('judges the size of a block against its own side, and keeps a wide one whatever its share', () => {
    const x = (ms: number) => (ms - T0) / H * 20 // 20 px per hour
    // 2 h of 9.7 kW charging, then 3 h of 0.4 kW discharging (6 % of the charge's energy, on the other side)
    const bl = blocks([...steps([9.7, 9.7]), ...steps([0, 0, -0.4, -0.4, -0.4], T0 + 2 * H)], x, 40, 26, 20)
    expect(placeLabels(bl, x, 400).map(v => [v.up, v.text])).toEqual([[true, '9.7 kW'], [false, '400 W']])
    // on the same side a small block keeps its value when it is at least widePx wide, not when just under
    const two = blocks(steps([10, 10, 0, 0, 0, 0, 0, 0, 0.9, 0.9], T0, H / 2), x => (x - T0) / H * 30, 40, 26, 20)
    expect(placeLabels(two, x => (x - T0) / H * 30, 800, 10, 0.1, 4, 30)).toHaveLength(2)
    expect(placeLabels(two, x => (x - T0) / H * 30, 800, 10, 0.1, 4, 31)).toHaveLength(1)
  })

  it('keeps a value inside the chart at either edge, and places a line that only gives', () => {
    const x = (ms: number) => (ms - T0) / H * 10
    const bl = blocks(steps([-1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, -1]), x, 40, 26, 20)
    const l = placeLabels(bl, x, 120)
    expect(l.every(v => !v.up)).toBe(true)
    expect(l[0].x).toBeCloseTo(l[0].width / 2)
    expect(l[1].x).toBeCloseTo(120 - l[1].width / 2)
  })

  it('writes a power as watts below one kilowatt', () => {
    expect(kwText(0.42)).toBe('420 W')
    expect(kwText(0.996)).toBe('1.0 kW')
    expect(kwText(-3.64)).toBe('3.6 kW')
    expect(kwText(11)).toBe('11 kW')
  })

  it('puts a value pill right of the line while it fits', () => {
    expect(pillLeft(100, 50, 200)).toBe(108)
    expect(pillLeft(150, 50, 200)).toBe(92)
  })
})

describe('the words', () => {
  it('says until when a block that holds now lasts, else when the next starts', () => {
    expect(nextWords('car', steps([3.6, 3.6, 0]), w, when)).toBe('charging until 2h')
    expect(nextWords('battery', steps([0, -0.4, -0.4]), w, when)).toBe('powers house 1h')
    expect(nextWords('cooling', steps([0, 0, 1]), w, when)).toBe('cools 2h')
    expect(nextWords('car', steps([0, 7]), w, when, true)).toBe('expected 1h')
    expect(nextWords('car', steps([0, 0.02]), w, when)).toBeNull()
  })

  it('says what a row does at a moment', () => {
    expect(atWords('battery', -0.42, '92 %')).toBe('gives 420 W · 92 %')
    expect(atWords('battery', 0, '90 %')).toBe('rests · 90 %')
    expect(atWords('car', 0, '40 %', { away: true })).toBe('away')
    expect(atWords('car', 7, null, { away: true, expected: true })).toBe('expected 7.0 kW')
    expect(atWords('heating', 0, '18.4 °C')).toBe('off · 18.4 °C')
    expect(atWords('cooling', 0.3, null)).toBe('cools')
  })

  it('folds resting rows only above eight and only two or more', () => {
    const row = (active: boolean, kw = 0) => ({ active, steps: steps([kw]) })
    expect(foldRows(Array.from({ length: 8 }, () => row(false))).folded).toHaveLength(0)
    const nine = [...Array.from({ length: 7 }, () => row(false)), row(true), row(false, 2)]
    expect(foldRows(nine)).toMatchObject({ shown: [nine[7], nine[8]] })
    expect(foldRows(nine).folded).toHaveLength(7)
    const one = [...Array.from({ length: 8 }, () => row(true)), row(false)]
    expect(foldRows(one).folded).toHaveLength(0)
  })
})

describe('the grid line of a power charge', () => {
  const pc = (thresholds: number[], peak: number | null, minimum = 0) => ({
    month_peak_kw: peak ?? 0,
    thresholds: thresholds.map(threshold_kw => ({ threshold_kw })),
    peaks: peak == null ? [] : [{ minimum_kw: minimum }],
  })
  it('is none without a power charge', () => {
    expect(gridLine(null)).toBeNull()
    expect(gridLine(pc([], null))).toBeNull()
  })
  it('is the threshold, or the month peak but at least its minimum', () => {
    expect(gridLine(pc([3], null))).toEqual({ kind: 'limit', kw: 3 })
    expect(gridLine(pc([], 4.1, 2.5))).toEqual({ kind: 'peak', kw: 4.1 })
    expect(gridLine(pc([], 1.2, 2.5))).toEqual({ kind: 'peak', kw: 2.5 })
  })
  it('with both kinds is the lower one', () => {
    expect(gridLine(pc([3], 4.1))).toEqual({ kind: 'limit', kw: 3 })
    expect(gridLine(pc([5], 4.1))).toEqual({ kind: 'peak', kw: 4.1 })
  })
  it('counts only what the grid has above it: just below, at and just above', () => {
    expect(aboveLine(steps([2.99, 3, 3.9]), 3)).toEqual([{ at: T0 + 2 * H, end: T0 + 3 * H, v: expect.closeTo(0.9, 6) }])
    expect(aboveLine(steps([3.01]), 3)).toHaveLength(1)
    expect(aboveLine(steps([1, 2]), 3)).toEqual([])
  })
})
