import type { SeriesContext, TimelineData } from './types'
import { describe, expect, it } from 'vitest'
import { plotTime } from '../plotTime'
import { buildTimeline, chips, defaultChips, PRICE_DOMAIN } from './build'
import { lineStyle, seriesFor, TINT } from './series'

const COLORS = {
  solar: '#b86e00', battery: '#2a78d6', import: '#e34948', export: '#e87ba4', home: '#6250d6',
  car: '#1baf7a', heating: '#eb6834', importAlt: '#a3302f', saving: '#008300', neutral: '#8b93a7',
}
const ctx = (category: string): SeriesContext => ({ category, colors: COLORS })

function data(extra: Partial<TimelineData> = {}): TimelineData {
  return {
    device_id: 'bat', view: 'short', now: '2026-12-08T12:07:00+00:00',
    start: '2026-12-08T00:05:00+00:00', end: '2026-12-08T18:00:00+00:00',
    step_minutes: 5, plan_step_minutes: 15, derived: false,
    measured: [
      { t: '2026-12-08T11:55:00+00:00', kw: 1, soc_pct: 40 },
      { t: '2026-12-08T12:00:00+00:00', kw: 1.2, soc_pct: 41 },
    ],
    plan: [
      { t: '2026-12-08T12:00:00+00:00', kw: 2, soc_pct: 45, value: null, reason: 'Cheap hour', mode: 'charge' },
      { t: '2026-12-08T12:15:00+00:00', kw: -1, soc_pct: 43, value: null, reason: null, mode: 'discharge' },
    ],
    outlook: [{ t: '2026-12-08T18:00:00+00:00', hours: 1, kw: 1.5, soc_pct: 80 }],
    intended: [{ t: '2026-12-08T11:45:00+00:00', kw: 1.5 }],
    price: {
      tariff_id: 'spot', tariff_label: 'Spot',
      variable: true,
      measured: [{ t: '2026-12-08T11:45:00+00:00', price: 0.2 }],
      day_ahead: [
        { t: '2026-12-08T12:00:00+00:00', price: 0.21, estimated: false },
        { t: '2026-12-08T12:15:00+00:00', price: 0.25, estimated: true },
      ],
      outlook: [{ t: '2026-12-08T18:00:00+00:00', hours: 1, price: 0.3 }],
    },
    value: null,
    pv_forecast: null,
    ...extra,
  }
}

const names = (traces: { name?: string }[]) => traces.map(t => t.name)

describe('segment styles', () => {
  it('draws every segment solid, the plan lighter and the outlook lightest', () => {
    expect(TINT.measured).toBeGreaterThan(TINT.plan)
    expect(TINT.plan).toBeGreaterThan(TINT.outlook)
    for (const segment of ['measured', 'plan', 'outlook'] as const) {
      expect(lineStyle(segment, '#000000').line.dash).toBeUndefined()
    }
    expect(lineStyle('measured', '#2a78d6').line.color).toBe('rgba(42,120,214,1)')
    expect(lineStyle('plan', '#2a78d6').line.color).toBe('rgba(42,120,214,0.5)')
    const { traces } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    // Short: power as lines; the plan's reason in its tooltip.
    expect(traces.find(t => t.name === 'Measured')!.mode).toBe('lines')
    const plan = traces.find(t => t.name === 'Plan')!
    expect(plan.mode).toBe('lines')
    expect(plan.customdata[0]).toContain('Cheap hour')
    const outlook = traces.find(t => t.name === 'Outlook')!
    expect(outlook.type).toBe('bar')
    expect(outlook.marker.pattern).toBeUndefined()
    expect(outlook.marker.color).toBe('rgba(42,120,214,0.2125)')
  })

  it('draws power as bars per hour in the mid view, the outlook as wide as its steps', () => {
    const mid = data({ view: 'mid', step_minutes: 60, outlook: [{ t: '2026-12-08T18:00:00+00:00', hours: 2, kw: 1.5, soc_pct: 80 }] })
    const { traces } = buildTimeline(mid, seriesFor('battery'), {}, ctx('battery'))
    for (const name of ['Measured', 'Plan', 'Outlook']) expect(traces.find(t => t.name === name)!.type).toBe('bar')
    expect(traces.find(t => t.name === 'Outlook')!.width).toEqual([2 * 3600_000 * 0.88])
    // Measured stronger than planned.
    expect(traces.find(t => t.name === 'Measured')!.marker.color).toBe('rgba(42,120,214,0.85)')
    expect(traces.find(t => t.name === 'Plan')!.marker.color).toBe('rgba(42,120,214,0.425)')
  })

  it('splits the day-ahead price into firm and estimated, and names the tariff', () => {
    const { traces, layout } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    expect(traces.find(t => t.name === 'Day-ahead price')!.line.color).toBe('rgba(227,73,72,0.5)')
    expect(traces.find(t => t.name === 'Estimated price')!.line.color).toBe('rgba(227,73,72,0.25)')
    expect(traces.filter(t => t.yaxis === 'y3').length).toBe(4)
    expect((layout.annotations as { text: string }[]).map(a => a.text)).toContain('Price · Spot')
  })

  it('names measured, plan and outlook on the chart and shades the future', () => {
    const { layout } = buildTimeline(data({ end: '2026-12-08T19:00:00+00:00' }), seriesFor('battery'), {}, ctx('battery'))
    const texts = (layout.annotations as { text: string }[]).map(a => a.text)
    expect(texts).toEqual(expect.arrayContaining(['now', 'measured', 'plan', 'outlook']))
    expect((layout.shapes as { type: string }[]).filter(s => s.type === 'rect')).toHaveLength(2)
    // Without a plan, the time after now is only "ahead".
    const measuredOnly = buildTimeline(data({ plan: [], outlook: [], price: { ...data().price, outlook: [] } }),
      seriesFor('consumer'), {}, ctx('consumer'))
    expect((measuredOnly.layout.annotations as { text: string }[]).map(a => a.text)).toContain('ahead')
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
    const flat = data({ price: { ...data().price, variable: false } })
    expect(buildTimeline(flat, seriesFor('battery'), {}, ctx('battery')).layout.yaxis3).toBeUndefined()
    const hidden = buildTimeline(data(), seriesFor('battery'), { price: false }, ctx('battery'))
    expect(hidden.layout.yaxis3).toBeUndefined()
    expect((hidden.layout.yaxis as { domain: number[] }).domain).toEqual([0, 1])
    const shown = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    expect((shown.layout.yaxis3 as { domain: number[] }).domain).toEqual(PRICE_DOMAIN)
  })

  it('show the solar forecast on a PV system by default', () => {
    const pv = data({
      plan: [], outlook: [],
      pv_forecast: { past: [{ t: '2026-12-08T11:00:00+00:00', kw: 2 }], plan: [{ t: '2026-12-08T12:15:00+00:00', kw: 3 }], outlook: [] },
    })
    expect(defaultChips(pv, seriesFor('pv')).pv_forecast).toBe(true)
    const { traces } = buildTimeline(pv, seriesFor('pv'), {}, ctx('pv'))
    expect(names(traces)).toContain('Solar forecast')
    // Production upwards.
    expect(traces.find(t => t.name === 'Measured')!.y[0]).toBe(-1)
  })

  it('offer only what has data', () => {
    const none = data({ intended: [] })
    expect(chips(none, seriesFor('battery'), {}).map(c => c.key)).toEqual(['soc', 'price'])
    const onDemand = buildTimeline(data(), seriesFor('battery'), { intended: true }, ctx('battery'))
    expect(names(onDemand.traces)).toContain('Planned then')
  })
})

describe('long view', () => {
  it('draws energy per day, without plan, price or now line', () => {
    const long = data({
      view: 'long', step_minutes: 1440, plan: [], outlook: [], intended: [],
      price: { tariff_id: null, tariff_label: null, variable: true, measured: [], day_ahead: [], outlook: [] },
      measured: [{ t: '2026-12-07T23:00:00+00:00', in_kwh: 4, out_kwh: 3 }],
    })
    const { traces, layout, shown } = buildTimeline(long, seriesFor('battery'), {}, ctx('battery'))
    expect(shown.map(s => s.key)).toEqual(['power'])
    expect(names(traces)).toEqual(['Charged', 'Discharged'])
    expect(traces[1].y).toEqual([-3])
    expect((layout.yaxis as { title: string }).title).toBe('kWh')
    expect(layout.shapes).toEqual([])
  })
})
