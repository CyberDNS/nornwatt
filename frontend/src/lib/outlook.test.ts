import { describe, expect, it } from 'vitest'
import { outlookDays, outlookSeries, type OutlookFlow } from './outlook'

const flow = (timestep: string, extra: Partial<OutlookFlow> = {}): OutlookFlow => ({
  timestep, hours: 1, pv_kw: 0, grid_import_kw: 0, grid_export_kw: 0, load_kw: 0.5,
  storage_kw: 0, ev_kw: {}, secondary_kw: [], import_price: 0.3, ...extra,
})

describe('outlook', () => {
  it('splits the batteries by direction and adds up cars and separately billed loads', () => {
    const s = outlookSeries([
      flow('2026-12-07T05:00:00+00:00', { storage_kw: 2, ev_kw: { a: 3, b: 1.5 }, grid_import_kw: 7 }),
      flow('2026-12-07T06:00:00+00:00', { storage_kw: -1.2, secondary_kw: [0.8, 0.2], load_kw: 0.5 }),
    ])
    expect(s.intoBatteries).toEqual([2, 0])
    expect(s.fromBatteries).toEqual([0, 1.2])
    expect(s.cars).toEqual([4.5, 0])
    expect(s.house).toEqual([0.5, 1.5])
    expect(s.fromGrid).toEqual([7, 0])
  })

  it('draws each bar as wide as its step, the first one may be shorter', () => {
    const s = outlookSeries([
      flow('2026-12-07T05:45:00+00:00', { hours: 0.25 }),
      flow('2026-12-07T06:00:00+00:00'),
    ])
    expect(s.widthMs).toEqual([900_000, 3600_000])
    expect(s.mid).toEqual(['2026-12-07T05:52:30.000Z', '2026-12-07T06:30:00.000Z'])
  })

  it('holds the price over each step, in cents', () => {
    const s = outlookSeries([flow('2026-12-07T05:00:00+00:00', { import_price: 0.412 })])
    expect(s.priceX).toEqual(['2026-12-07T05:00:00.000Z', '2026-12-07T06:00:00.000Z'])
    expect(s.priceCt.map(v => Math.round(v! * 10) / 10)).toEqual([41.2, 41.2])
  })

  it('names the days it covers', () => {
    expect(outlookDays([])).toBe('')
    expect(outlookDays([flow('2026-12-07T10:00:00'), flow('2026-12-07T11:00:00')], 'en')).toBe('Monday')
    expect(outlookDays([flow('2026-12-07T10:00:00'), flow('2026-12-09T11:00:00')], 'en')).toBe('Monday to Wednesday')
  })
})
