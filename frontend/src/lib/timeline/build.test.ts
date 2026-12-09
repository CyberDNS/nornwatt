import type { Row, SeriesContext, TimelineData } from './types'
import { describe, expect, it } from 'vitest'
import { plotTime } from '../plotTime'
import { buildTimeline, chips, defaultChips, PRICE_DOMAIN } from './build'
import { lineStyle, seriesFor, TINT } from './series'

const COLORS = {
  solar: '#b86e00', battery: '#2a78d6', import: '#e34948', export: '#e87ba4', home: '#6250d6',
  car: '#1baf7a', heating: '#eb6834', importAlt: '#a3302f', saving: '#008300', neutral: '#8b93a7',
}
const ctx = (category: string): SeriesContext => ({ category, colors: COLORS })

const past = (rows: Row[]) => ({ kind: 'past' as const, start: '2026-12-08T00:05:00+00:00', end: '2026-12-08T12:07:00+00:00', step_minutes: 5, rows })
const plan = (rows: Row[]) => ({ kind: 'plan' as const, start: '2026-12-08T12:00:00+00:00', end: '2026-12-08T18:00:00+00:00', step_minutes: 15, rows })
const outlook = (rows: Row[]) => ({ kind: 'outlook' as const, start: '2026-12-08T18:00:00+00:00', end: '2026-12-08T19:00:00+00:00', step_minutes: null, rows })

function data(extra: Partial<TimelineData> = {}): TimelineData {
  return {
    device_id: 'bat', view: 'short', now: '2026-12-08T12:07:00+00:00',
    start: '2026-12-08T00:05:00+00:00', end: '2026-12-08T19:00:00+00:00',
    plan_end: '2026-12-08T18:00:00+00:00', outlook_end: '2026-12-08T19:00:00+00:00',
    derived: false,
    tariff: { id: 'spot', label: 'Spot', variable: true },
    band: null,
    car_target: null,
    columns: ['kw', 'soc_pct', 'intended_kw', 'price'],
    segments: [
      past([
        { t: '2026-12-08T11:55:00+00:00', kw: 1, soc_pct: 40, intended_kw: 1.5, price: 0.2, price_source: 'actual' },
        { t: '2026-12-08T12:00:00+00:00', kw: 1.2, soc_pct: 41, intended_kw: null, price: 0.2, price_source: 'actual' },
      ]),
      plan([
        { t: '2026-12-08T12:00:00+00:00', kw: 2, soc_pct: 45, reason: 'Cheap hour', mode: 'charge', price: 0.21, price_source: 'day_ahead' },
        { t: '2026-12-08T12:15:00+00:00', kw: -1, soc_pct: 43, reason: null, mode: 'discharge', price: 0.25, price_source: 'estimated' },
      ]),
      outlook([{ t: '2026-12-08T18:00:00+00:00', hours: 1, kw: 1.5, soc_pct: 80, price: 0.3, price_source: 'estimated' }]),
    ],
    ...extra,
  }
}

const names = (traces: { name?: string }[]) => traces.map(t => t.name)

describe('segment styles', () => {
  it('draws every segment solid, the plan lighter and the outlook lightest', () => {
    expect(TINT.measured).toBeGreaterThan(TINT.plan)
    expect(TINT.plan).toBeGreaterThan(TINT.outlook)
    for (const look of ['measured', 'plan', 'outlook'] as const) {
      expect(lineStyle(look, '#000000').line.dash).toBeUndefined()
    }
    expect(lineStyle('measured', '#2a78d6').line.color).toBe('rgba(42,120,214,1)')
    expect(lineStyle('plan', '#2a78d6').line.color).toBe('rgba(42,120,214,0.5)')
    const { traces } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    // Short: power as lines; the plan's reason in its tooltip.
    expect(traces.find(t => t.name === 'Measured')!.mode).toBe('lines')
    const p = traces.find(t => t.name === 'Plan')!
    expect(p.mode).toBe('lines')
    expect(p.customdata[0]).toContain('Cheap hour')
    // The plan's last step holds for its 15 minutes.
    expect(p.x.at(-1)).toBe(plotTime('2026-12-08T12:30:00.000Z'))
    const o = traces.find(t => t.name === 'Outlook')!
    expect(o.type).toBe('bar')
    expect(o.marker.color).toBe('rgba(42,120,214,0.2125)')
  })

  it('draws power as bars per hour in the mid view, the outlook as wide as its steps', () => {
    const d = data({ view: 'mid' })
    d.segments[0].step_minutes = 60
    d.segments[1].step_minutes = 60
    d.segments[2].rows[0].hours = 2
    const { traces } = buildTimeline(d, seriesFor('battery'), {}, ctx('battery'))
    for (const name of ['Measured', 'Plan', 'Outlook']) expect(traces.find(t => t.name === name)!.type).toBe('bar')
    expect(traces.find(t => t.name === 'Outlook')!.width).toEqual([2 * 3600_000 * 0.88])
    expect(traces.find(t => t.name === 'Plan')!.width).toEqual([3600_000 * 0.88, 3600_000 * 0.88])
    // Measured stronger than planned.
    expect(traces.find(t => t.name === 'Measured')!.marker.color).toBe('rgba(42,120,214,0.85)')
    expect(traces.find(t => t.name === 'Plan')!.marker.color).toBe('rgba(42,120,214,0.425)')
  })

  it('splits the price by its source, each step drawn over its length, and names the tariff', () => {
    const { traces, layout } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    const prices = traces.filter(t => t.yaxis === 'y3')
    expect(names(prices)).toEqual(['Paid', 'Day-ahead price', 'Estimated price'])
    expect(prices[0].line.color).toBe('rgba(227,73,72,1)')
    expect(prices[1].line.color).toBe('rgba(227,73,72,0.5)')
    expect(prices[2].line.color).toBe('rgba(227,73,72,0.25)')
    // Paid: two 5-minute steps in a row, one line.
    expect(prices[0].y).toEqual([20, 20, 20, 20])
    // Estimated: 12:15 for 15 minutes, then (after a gap) the outlook hour.
    expect(prices[2].x[1]).toBe(plotTime('2026-12-08T12:30:00.000Z'))
    expect(prices[2].y).toEqual([25, 25, null, 30, 30])
    expect((layout.annotations as { text: string }[]).map(a => a.text)).toContain('Price · Spot')
  })

  it('names measured, plan and outlook on the chart and shades the future from the segments', () => {
    const { layout } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    const texts = (layout.annotations as { text: string }[]).map(a => a.text)
    expect(texts).toEqual(expect.arrayContaining(['now', 'measured', 'plan', 'outlook']))
    const rects = (layout.shapes as { type: string, x0: string, x1: string }[]).filter(s => s.type === 'rect')
    expect(rects.map(r => [r.x0, r.x1])).toEqual([
      [plotTime('2026-12-08T12:07:00+00:00'), plotTime('2026-12-08T18:00:00+00:00')],
      [plotTime('2026-12-08T18:00:00+00:00'), plotTime('2026-12-08T19:00:00+00:00')],
    ])
    // Without a plan of its own, the time after now is only "ahead".
    const d = data({ columns: ['kw', 'price'], outlook_end: null })
    d.segments = [d.segments[0], plan([{ t: '2026-12-08T12:00:00+00:00', price: 0.2, price_source: 'day_ahead' }])]
    const ahead = buildTimeline(d, seriesFor('consumer'), {}, ctx('consumer'))
    const aheadTexts = (ahead.layout.annotations as { text: string }[]).map(a => a.text)
    expect(aheadTexts).toContain('ahead')
    expect(aheadTexts).not.toContain('outlook')
  })

  it('draws a now line except in the long view', () => {
    const { layout } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    const line = (layout.shapes as { type: string, x0: string }[]).find(s => s.type === 'line')!
    expect(line.x0).toBe(plotTime('2026-12-08T12:07:00+00:00'))
  })
})

describe('chips', () => {
  it('start as the series say: SoC and price on, plan vs. measured off', () => {
    expect(defaultChips(data(), seriesFor('battery'))).toEqual({ intended: false, soc: true, price: true })
    const { shown } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    expect(shown.map(s => s.key)).toEqual(['power', 'soc', 'price'])
  })

  it('show the price only with a variable tariff, and it can be hidden', () => {
    const flat = data({ tariff: { id: 'flat', label: 'Flat', variable: false } })
    expect(buildTimeline(flat, seriesFor('battery'), {}, ctx('battery')).layout.yaxis3).toBeUndefined()
    const hidden = buildTimeline(data(), seriesFor('battery'), { price: false }, ctx('battery'))
    expect(hidden.layout.yaxis3).toBeUndefined()
    expect((hidden.layout.yaxis as { domain: number[] }).domain).toEqual([0, 1])
    const shown = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    expect((shown.layout.yaxis3 as { domain: number[] }).domain).toEqual(PRICE_DOMAIN)
  })

  it('show the solar forecast on a PV system by default', () => {
    const pv = data({
      columns: ['kw', 'pv_forecast_kw'],
      segments: [
        past([{ t: '2026-12-08T11:00:00+00:00', kw: -1, pv_forecast_kw: 2 }]),
        plan([{ t: '2026-12-08T12:15:00+00:00', pv_forecast_kw: 3 }]),
      ],
    })
    expect(defaultChips(pv, seriesFor('pv')).pv_forecast).toBe(true)
    const { traces } = buildTimeline(pv, seriesFor('pv'), {}, ctx('pv'))
    expect(names(traces)).toEqual(expect.arrayContaining(['Solar forecast', 'Forecast then']))
    // Production upwards.
    expect(traces.find(t => t.name === 'Measured')!.y[0]).toBe(1)
  })

  it('offer only what has data', () => {
    const none = data({ columns: ['kw', 'soc_pct', 'price'] })
    expect(chips(none, seriesFor('battery'), {}).map(c => c.key)).toEqual(['soc', 'price'])
    const onDemand = buildTimeline(data(), seriesFor('battery'), { intended: true }, ctx('battery'))
    const then = onDemand.traces.find(t => t.name === 'Planned then')!
    expect(then.y.slice(0, 2)).toEqual([1.5, null])
  })

  it('show the car charge level with its target on a charger', () => {
    const cp = data({
      columns: ['kw', 'car_soc_pct', 'price'],
      car_target: { soc_pct: 80, by: '2026-12-08T17:00:00+00:00' },
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: 40 }]),
        plan([{ t: '2026-12-08T12:00:00+00:00', kw: 11, car_soc_pct: 45 }]),
      ],
    })
    expect(chips(cp, seriesFor('charger'), {}).map(c => c.key)).toEqual(['car_soc', 'price'])
    const { traces, layout } = buildTimeline(cp, seriesFor('charger'), {}, ctx('charger'))
    expect(names(traces)).toEqual(expect.arrayContaining(['Car charge level', 'Planned car charge level', 'Target']))
    expect(traces.find(t => t.name === 'Target')!.y).toEqual([80])
    expect(traces.find(t => t.name === 'Target')!.yaxis).toBe('y2')
    expect((layout.yaxis2 as { title: string }).title).toBe('%')
    // Without a car there is no chip.
    expect(chips(data({ columns: ['kw'] }), seriesFor('charger'), {}).map(c => c.key)).toEqual([])
  })

  it('offer the expected consumption of a load, off at first', () => {
    const tv = data({
      columns: ['kw', 'forecast_kw', 'price'],
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0.3 }]),
        plan([{ t: '2026-12-08T12:00:00+00:00', forecast_kw: 0.5 }, { t: '2026-12-08T12:15:00+00:00', forecast_kw: 0.6 }]),
        outlook([{ t: '2026-12-08T18:00:00+00:00', hours: 1, forecast_kw: 0.7 }]),
      ],
    })
    expect(defaultChips(tv, seriesFor('consumer')).forecast).toBe(false)
    expect(chips(tv, seriesFor('consumer'), {}).map(c => c.key)).toEqual(['forecast', 'price'])
    const { traces } = buildTimeline(tv, seriesFor('consumer'), { forecast: true }, ctx('consumer'))
    const f = traces.find(t => t.name === 'Expected consumption')!
    expect(f.y).toEqual([0.5, 0.6, 0.7, 0.7])
    expect(f.line.color).toBe('rgba(42,120,214,0.5)')
    expect(chips(data(), seriesFor('consumer'), {}).map(c => c.key)).not.toContain('forecast')
  })
})

describe('long view', () => {
  it('draws energy per day, without plan, price or now line', () => {
    const long = data({
      view: 'long', plan_end: null, outlook_end: null, columns: ['in_kwh', 'out_kwh'],
      segments: [{ kind: 'past', start: '2026-12-07T23:00:00+00:00', end: '2026-12-08T12:07:00+00:00', step_minutes: 1440,
        rows: [{ t: '2026-12-06T23:00:00+00:00', in_kwh: null, out_kwh: null }, { t: '2026-12-07T23:00:00+00:00', in_kwh: 4, out_kwh: 3 }] }],
    })
    const { traces, layout, shown } = buildTimeline(long, seriesFor('battery'), {}, ctx('battery'))
    expect(shown.map(s => s.key)).toEqual(['power'])
    expect(names(traces)).toEqual(['Charged', 'Discharged'])
    expect(traces[1].y).toEqual([-3])
    expect((layout.yaxis as { title: string }).title).toBe('kWh')
    expect(layout.shapes).toEqual([])
  })
})
