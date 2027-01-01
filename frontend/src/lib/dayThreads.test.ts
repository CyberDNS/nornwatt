import { describe, expect, it } from 'vitest'
import type { PlanStep } from '../api'
import { foldLines, hourTicks, planRuns, priceLine, pricePoints, windowFrom, xOf } from './dayThreads'

const T0 = Date.UTC(2026, 5, 1, 10, 0)
const H = 3_600_000
const iso = (ms: number) => new Date(ms).toISOString()
const step = (h: number, mode: string, kw: number): PlanStep => ({ ts: iso(T0 + h * H), mode, planned_kw: kw })

describe('the window', () => {
  it('places a moment in per cent and clamps outside', () => {
    const w = windowFrom(T0)
    expect(xOf(w, T0 + 6 * H)).toBe(25)
    expect(xOf(w, T0 - H)).toBe(0)
    expect(xOf(w, T0 + 30 * H)).toBe(100)
  })
})

describe('the price', () => {
  const w = windowFrom(T0)
  const rows = (prices: number[]) => prices.map((price, i) => ({ t: iso(T0 + i * 6 * H), price, hours: 6 }))

  it('has the price now, the cheapest with its time and the cheapest quarter in green', () => {
    const line = priceLine(pricePoints(rows([0.30, 0.20, 0.10, 0.25]), w), w)
    expect(line.fixed).toBe(false)
    expect(line.now?.price).toBe(0.30)
    expect(line.cheapest?.price).toBe(0.10)
    expect(line.cheapest?.at).toBe(T0 + 12 * H)
    expect(line.bars.map(b => b.cheap)).toEqual([false, false, true, false])
    expect(line.zero).toBe(0)
  })

  it('draws negative prices below a zero line', () => {
    const line = priceLine(pricePoints(rows([0.30, -0.10, 0.10, 0.20]), w), w)
    expect(line.zero).toBeCloseTo(25)
    const neg = line.bars[1]
    expect(neg.negative).toBe(true)
    expect(neg.bottom + neg.height).toBeCloseTo(line.zero)
    expect(line.bars[0].bottom).toBeCloseTo(line.zero)
  })

  it('shows no bars and no cheapest time for a fixed price', () => {
    const same = priceLine(pricePoints(rows([0.3, 0.3, 0.3, 0.3]), w), w)
    expect(same).toMatchObject({ fixed: true, bars: [], cheapest: null })
    expect(same.now?.price).toBe(0.3)
    expect(priceLine(pricePoints(rows([0.3, 0.2, 0.1, 0.2]), w), w, false).fixed).toBe(true)
  })

  it('has nothing without prices', () => {
    expect(priceLine([], w)).toMatchObject({ now: null, cheapest: null, bars: [] })
  })

  it('takes a step that began before now as the price now, and leaves out the ones after the window', () => {
    const early = windowFrom(T0 - 0.1 * H)
    const pts = pricePoints([{ t: iso(T0 - 0.25 * H), price: 0.4 }, { t: iso(T0), price: 0.3 }, { t: iso(T0 + 25 * H), price: 0.1 }], early)
    expect(pts.map(p => p.price)).toEqual([0.4, 0.3])
    expect(priceLine(pts, early).now?.price).toBe(0.4)
  })

  it('never takes a step that starts after now as the price now', () => {
    const late = windowFrom(T0 - 0.2 * H)
    const line = priceLine(pricePoints([{ t: iso(T0), price: 0.47 }, { t: iso(T0 + H), price: 0.3 }], late), late)
    expect(line.now).toBeNull()
    expect(line.bars).toHaveLength(2)
  })
})

describe('the hours', () => {
  it('names every sixth hour of the wall clock', () => {
    expect(hourTicks(windowFrom(T0), 6, 'UTC').map(t => t.hour)).toEqual([12, 18, 0, 6])
  })

  it('stays on the wall clock on the day the clock goes back', () => {
    // Berlin, 25 Oct 2026: 03:00 CEST becomes 02:00 CET; 25 real hours until midnight.
    const from = Date.UTC(2026, 9, 24, 22, 0) // 00:00 CEST
    const ticks = hourTicks(windowFrom(from), 6, 'Europe/Berlin')
    expect(ticks.map(t => t.hour)).toEqual([6, 12, 18])
    expect(ticks[0].at).toBe(Date.UTC(2026, 9, 25, 5, 0)) // 06:00 CET is 7 real hours after midnight
  })

  it('stays on the wall clock on the day the clock goes forward', () => {
    const from = Date.UTC(2026, 2, 28, 23, 0) // 00:00 CET, 29 Mar 2026
    expect(hourTicks(windowFrom(from), 6, 'Europe/Berlin')[0].at).toBe(Date.UTC(2026, 2, 29, 4, 0)) // 06:00 CEST
  })
})

describe('the blocks of a line', () => {
  const w = windowFrom(T0)

  it('is flat while the device rests', () => {
    expect(planRuns([step(0, 'idle', 0), step(1, 'idle', 0)], w)).toEqual([])
  })

  it('puts taking above and giving below, at the times of the plan', () => {
    const runs = planRuns([step(0, 'idle', 0), step(2, 'charge_from_grid', 3), step(3, 'idle', 0), step(6, 'discharge', -1.5), step(7, 'idle', 0)], w, { stepMinutes: 60 })
    expect(runs).toHaveLength(2)
    expect(runs[0]).toMatchObject({ up: true, expected: false, at: T0 + 2 * H, end: T0 + 3 * H })
    expect(runs[0].left).toBeCloseTo(100 * 2 / 24)
    expect(runs[0].width).toBeCloseTo(100 / 24)
    expect(runs[1]).toMatchObject({ up: false, at: T0 + 6 * H })
    expect(runs[1].height).toBeLessThan(runs[0].height)
  })

  it('joins neighbouring steps of the same power into one block', () => {
    const runs = planRuns([step(1, 'run', 2), step(2, 'run', 2), step(3, 'standby', 0)], w, { stepMinutes: 60 })
    expect(runs).toHaveLength(1)
    expect(runs[0].end).toBe(T0 + 3 * H)
  })

  it('marks a car that is not plugged in as expected', () => {
    const runs = planRuns([step(8, 'charge_from_grid', 11), step(9, 'idle', 0)], w, { expected: true, stepMinutes: 60 })
    expect(runs[0].expected).toBe(true)
  })

  it('cuts a step that began before now at now, and leaves out those after the window', () => {
    const runs = planRuns([step(-0.5, 'run', 1), step(0.5, 'idle', 0), step(24, 'run', 1)], w, { stepMinutes: 60 })
    expect(runs).toHaveLength(1)
    expect(runs[0]).toMatchObject({ left: 0, at: T0 })
  })
})

describe('the fold', () => {
  const line = (n: number, busy: boolean) => ({ id: n, active: false, runs: busy ? [{} as never] : [] })

  it('shows every line up to the limit', () => {
    const lines = Array.from({ length: 8 }, (_, i) => line(i, false))
    expect(foldLines(lines).folded).toEqual([])
  })

  it('folds the resting lines above the limit', () => {
    const lines = [...Array.from({ length: 6 }, (_, i) => line(i, true)), line(6, false), line(7, false), line(8, false)]
    const { shown, folded } = foldLines(lines)
    expect(shown).toHaveLength(6)
    expect(folded.map(l => l.id)).toEqual([6, 7, 8])
  })

  it('does not fold a single resting line', () => {
    const lines = [...Array.from({ length: 8 }, (_, i) => line(i, true)), line(8, false)]
    expect(foldLines(lines).folded).toEqual([])
  })
})
