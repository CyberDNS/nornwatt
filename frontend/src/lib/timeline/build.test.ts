import type { Lane, Row, SeriesContext, TimelineData } from './types'
import { describe, expect, it } from 'vitest'
import { plotFormat, plotTime } from '../plotTime'
import { buildLanes, buildTimeline, chips, defaultChips, laneChips, laneLayout, MAX_LANES, PRICE_DOMAIN, visibleLanes } from './build'
import { carTargetTraces, COMBINED, LAYERS, laneSeries, lineStyle, price, seriesFor, TINT } from './series'

const COLORS = {
  solar: '#b86e00', battery: '#2a78d6', import: '#e34948', export: '#e87ba4', home: '#6250d6',
  car: '#1baf7a', heating: '#eb6834', importAlt: '#a3302f', saving: '#008300', neutral: '#8b93a7',
  soc: '#3d4a63', appliance: '#6250d6', gridImport: '#e34948', gridExport: '#e87ba4',
}
const ctx = (category: string): SeriesContext => ({ category, colors: COLORS })
/** A battery alone on its chart, with its price strip. */
const laneOf = (d: TimelineData): [Lane[], { data: TimelineData, descriptor: typeof price }] => {
  const series = seriesFor('battery')
  return [[{ key: 'bat', title: null, data: d, ctx: ctx('battery'), descriptors: series.filter(s => s.axis !== 'price') }],
    { data: d, descriptor: series.find(s => s.axis === 'price')! }]
}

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
    car_targets: [], car_charge_limit_pct: null,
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
      expect(lineStyle(look, '#000000').line!.dash).toBeUndefined()
    }
    expect(lineStyle('measured', '#2a78d6').line!.color).toBe('rgba(42,120,214,1)')
    expect(lineStyle('plan', '#2a78d6').line!.color).toBe('rgba(42,120,214,0.5)')
    const { traces } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    // Short: power as lines; the plan's reason in its tooltip.
    expect(traces.find(t => t.name === 'Measured')!.mode).toBe('lines')
    const p = traces.find(t => t.name === 'Plan')!
    expect(p.mode).toBe('lines')
    expect(p.customdata![0]).toContain('Cheap hour')
    // The plan's last step holds for its 15 minutes.
    expect(p.x!.at(-1)).toBe(plotTime('2026-12-08T12:30:00.000Z'))
    const o = traces.find(t => t.name === 'Outlook')!
    expect(o.type).toBe('bar')
    expect(o.marker!.color).toBe('rgba(42,120,214,0.2125)')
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
    expect(traces.find(t => t.name === 'Measured')!.marker!.color).toBe('rgba(42,120,214,0.85)')
    expect(traces.find(t => t.name === 'Plan')!.marker!.color).toBe('rgba(42,120,214,0.425)')
  })

  it('splits the price by its source, each step drawn over its length, and names the tariff', () => {
    const { traces, layout } = buildTimeline(data(), seriesFor('battery'), {}, ctx('battery'))
    const prices = traces.filter(t => t.yaxis === 'y3')
    expect(names(prices)).toEqual(['Paid', 'Day-ahead price', 'Estimated price'])
    expect(prices[0].line!.color).toBe('rgba(227,73,72,1)')
    expect(prices[1].line!.color).toBe('rgba(227,73,72,0.5)')
    expect(prices[2].line!.color).toBe('rgba(227,73,72,0.25)')
    // Paid: two 5-minute steps in a row, one line.
    expect(prices[0].y).toEqual([20, 20, 20, 20])
    // Estimated: 12:15 for 15 minutes, then (after a gap) the outlook hour.
    expect(prices[2].x![1]).toBe(plotTime('2026-12-08T12:30:00.000Z'))
    expect(prices[2].y).toEqual([25, 25, null, 30, 30])
    expect((layout.annotations as { text: string }[]).map(a => a.text)).toContain('Price · Spot')
  })

  it('names the tariff above the price strip, off the price line, cut on a narrow chart with its whole text on hover', () => {
    const label = (narrow: boolean, tariff: string) => {
      const d = data({ tariff: { id: 'spot', label: tariff, variable: true } })
      const { layout } = buildLanes(...laneOf(d), {}, COLORS, { narrow })
      const strip = (layout.yaxis3 as { domain: [number, number] }).domain
      const a = (layout.annotations as { text: string, y: number, yanchor: string, hovertext?: string }[])
        .find(x => x.text.startsWith('Price'))!
      return { a, top: strip[1] }
    }
    const { a, top } = label(false, 'Spot')
    expect([a.y, a.yanchor]).toEqual([top, 'bottom'])
    const long = 'Household · Heatpump 17,80 ct, fixed · Second tariff'
    expect(label(false, long).a.text).toBe(`Price · ${long}`)
    const cut = label(true, long).a
    expect(cut.text.length).toBeLessThanOrEqual(48)
    expect(cut.text.endsWith('…')).toBe(true)
    expect(cut.hovertext).toBe(`Price · ${long}`)
    expect(label(true, 'Spot').a.hovertext).toBeUndefined()
  })

  it('leaves "now" out on a narrow chart where it would lie over the first lane\'s title, and keeps it elsewhere', () => {
    const texts = (narrow: boolean, title: string | null, nowAt: string) => {
      const [lanes, price] = laneOf(data({ start: '2026-12-08T00:00:00+00:00', end: '2026-12-08T10:00:00+00:00', now: nowAt }))
      lanes[0].title = title
      const { layout } = buildLanes(lanes, price, {}, COLORS, { narrow })
      return (layout.annotations as { text: string }[]).map(a => a.text)
    }
    const title = 'Consumption and solar'
    // Near the left edge, inside the title: the word goes, the line and "measured" stay.
    expect(texts(true, title, '2026-12-08T03:00:00+00:00')).not.toContain('now')
    expect(texts(true, title, '2026-12-08T03:00:00+00:00')).toContain('measured')
    // Well to the right of the title's end: it stays.
    expect(texts(true, title, '2026-12-08T09:00:00+00:00')).toContain('now')
    // No title, or a wide chart: it stays wherever now is.
    expect(texts(true, null, '2026-12-08T03:00:00+00:00')).toContain('now')
    expect(texts(false, title, '2026-12-08T03:00:00+00:00')).toContain('now')
  })

  it('judges the overlap on the real plot width: "Combined" with a second axis, now at about 26 % of the range', () => {
    const texts = (nowAt: string) => {
      const [lanes, price] = laneOf(data({ start: '2026-12-08T00:00:00+00:00', end: '2026-12-08T10:00:00+00:00', now: nowAt }))
      lanes[0].title = 'Combined'
      const { layout } = buildLanes(lanes, price, {}, COLORS, { narrow: true })
      return (layout.annotations as { text: string }[]).map(a => a.text)
    }
    expect(texts('2026-12-08T02:36:00+00:00')).not.toContain('now')
    // Just left of the limit (about 33 %) it goes, just right of it it stays.
    expect(texts('2026-12-08T03:10:00+00:00')).not.toContain('now')
    expect(texts('2026-12-08T03:30:00+00:00')).toContain('now')
  })

  it('keeps the date at every tick on a wide chart and leaves it to the narrow axis on a narrow one', () => {
    const x = (narrow: boolean) => buildLanes(...laneOf(data()), {}, COLORS, { narrow }).layout.xaxis as Record<string, unknown>
    expect(x(false).tickformat).toBe(plotFormat('timeOverDay'))
    expect(x(true).tickformat).toBeUndefined()
    expect((x(true).tickformatstops as { value: string }[])[0].value).toBe(`${plotFormat('time')}\n%a ${plotFormat('date')}`)
  })

  it('names both edges of an estimated price\'s range in its tooltip, the price without a range alone', () => {
    const d = data()
    d.segments[2] = outlook([
      { t: '2026-12-08T18:00:00+00:00', hours: 1, price: 0.63, price_source: 'estimated', price_low: 0.545, price_high: 0.654 },
      { t: '2026-12-08T19:00:00+00:00', hours: 1, price: 0.6, price_source: 'estimated' },
    ])
    const estimated = price.build(d, ctx('battery')).find(t => t.name === 'Estimated price')!
    expect(estimated.hovertemplate).toContain('%{customdata}')
    expect(estimated.customdata).toEqual(['', '', '', '<br>range 54.5–65.4 ct/kWh', '<br>range 54.5–65.4 ct/kWh', '', ''])
    // Published prices have no range to name.
    expect(price.build(d, ctx('battery')).find(t => t.name === 'Paid')!.hovertemplate).not.toContain('customdata')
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
    expect(traces.find(t => t.name === 'Measured')!.y![0]).toBe(1)
  })

  it('offer only what has data', () => {
    const none = data({ columns: ['kw', 'soc_pct', 'price'] })
    expect(chips(none, seriesFor('battery'), {}).map(c => c.key)).toEqual(['soc', 'price'])
    const onDemand = buildTimeline(data(), seriesFor('battery'), { intended: true }, ctx('battery'))
    const then = onDemand.traces.find(t => t.name === 'Planned then')!
    expect(then.y!.slice(0, 2)).toEqual([1.5, null])
  })

  it('show the car charge level with its target on a charger', () => {
    const cp = data({
      columns: ['kw', 'car_soc_pct', 'price'],
      car_targets: [{ soc_pct: 80, by: '2026-12-08T17:00:00+00:00', source: 'weekly' }],
      car_charge_limit_pct: 90,
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: 40 }]),
        plan([{ t: '2026-12-08T12:00:00+00:00', kw: 11, car_soc_pct: 45 }]),
      ],
    })
    expect(chips(cp, seriesFor('charger'), {}).map(c => c.key)).toEqual(['car_soc', 'price'])
    const { traces, layout } = buildTimeline(cp, seriesFor('charger'), {}, ctx('charger'))
    expect(names(traces)).toEqual(expect.arrayContaining(['Car charge level', 'Planned car charge level', 'Weekly target']))
    expect(traces.find(t => t.name === 'Weekly target')!.y).toEqual([80])
    expect(traces.find(t => t.name === 'Weekly target')!.yaxis).toBe('y2')
    expect((layout.yaxis2 as { title: string }).title).toBe('%')
    // Without a car there is no chip.
    expect(chips(data({ columns: ['kw'] }), seriesFor('charger'), {}).map(c => c.key)).toEqual([])
  })

  it('draw a car that is away falling from its last level to the arrival level at the expected plug-in', () => {
    // Back at 14:05 with 30 %; the plan's first step with a level starts at 14:15.
    const away = data({
      columns: ['kw', 'car_soc_pct'],
      expected: { charger_id: 'cp', from: '2026-12-08T14:05:00+00:00', soc_pct: 30, probability: 0.8,
        target_soc_pct: 80, target_by: '2026-12-09T06:00:00+00:00' },
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: 45 }]),
        plan([
          { t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: null },
          { t: '2026-12-08T14:00:00+00:00', kw: 0, car_soc_pct: null },
          { t: '2026-12-08T14:15:00+00:00', kw: 11, car_soc_pct: 33 },
          { t: '2026-12-08T14:30:00+00:00', kw: 11, car_soc_pct: 36 },
        ]),
      ],
    })
    const { traces } = buildTimeline(away, seriesFor('charger'), {}, ctx('charger'))
    const planned = traces.find(t => t.name === 'Planned car charge level')!
    expect(planned.x).toEqual([
      plotTime('2026-12-08T12:00:00+00:00'), plotTime('2026-12-08T14:05:00+00:00'),
      plotTime('2026-12-08T14:30:00+00:00'), plotTime('2026-12-08T14:45:00+00:00'),
    ])
    // No step at or after the plug-in: the arrival level, then the plan.
    expect(planned.y).toEqual([45, 30, 33, 36])
    // A plugged-in car (no expected session) as before: from its last level at the plan's first step.
    const plugged = buildTimeline({ ...away, expected: null }, seriesFor('charger'), {}, ctx('charger'))
    const before = plugged.traces.find(t => t.name === 'Planned car charge level')!
    expect(before.x![0]).toEqual(plotTime('2026-12-08T14:15:00+00:00'))
    expect(before.y).toEqual([45, 33, 36])
  })

  it('draws an away car from its last level to the arrival when the return is on a step boundary', () => {
    // Back at 14:00 with 30 %: the step ending then (13:45) carries the arrival level.
    const away = data({
      columns: ['kw', 'car_soc_pct'],
      expected: { charger_id: 'cp', from: '2026-12-08T14:00:00+00:00', soc_pct: 30, probability: 0.8,
        target_soc_pct: 80, target_by: '2026-12-09T06:00:00+00:00' },
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: 45 }]),
        plan([
          { t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: null },
          { t: '2026-12-08T13:45:00+00:00', kw: 0, car_soc_pct: 30 },
          { t: '2026-12-08T14:00:00+00:00', kw: 11, car_soc_pct: 33 },
        ]),
      ],
    })
    const planned = buildTimeline(away, seriesFor('charger'), {}, ctx('charger')).traces
      .find(t => t.name === 'Planned car charge level')!
    // No stale level at 13:45: from the last level straight to the arrival level.
    expect(planned.x![0]).toEqual(plotTime('2026-12-08T12:00:00+00:00'))
    expect(planned.x![1]).toEqual(plotTime('2026-12-08T14:00:00+00:00'))
    expect(planned.y).toEqual([45, 30, 30, 33])
  })

  it('leaves a gap in a plugged-in car\'s level while it is away on a trip', () => {
    const trip = data({
      columns: ['kw', 'car_soc_pct'],
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: 90 }]),
        plan([
          { t: '2026-12-08T12:00:00+00:00', kw: 0, car_soc_pct: 90 },
          { t: '2026-12-08T12:15:00+00:00', kw: 0, car_soc_pct: null },
          { t: '2026-12-08T12:30:00+00:00', kw: 0, car_soc_pct: null },
          { t: '2026-12-08T12:45:00+00:00', kw: 11, car_soc_pct: 70 },
        ]),
      ],
    })
    const planned = buildTimeline(trip, seriesFor('charger'), {}, ctx('charger')).traces
      .find(t => t.name === 'Planned car charge level')!
    // 90 until the trip, a break while it is away, then the level it comes home with.
    expect(planned.y).toEqual([90, 90, null, 70])
  })

  describe('the targets of the car\'s charge plan', () => {
    // 90 % tonight (weekly), 100 % tomorrow morning (override), one after the range.
    const plans = data({
      columns: ['kw', 'car_soc_pct'],
      end: '2026-12-09T19:00:00+00:00',
      car_charge_limit_pct: 90,
      car_targets: [
        { soc_pct: 90, by: '2026-12-08T17:00:00+00:00', source: 'weekly' },
        { soc_pct: 100, by: '2026-12-09T06:00:00+00:00', source: 'override' },
        { soc_pct: 80, by: '2026-12-10T06:00:00+00:00', source: 'weekly' },
      ],
    })
    it('marks every target in range, an override apart from a weekly one', () => {
        const traces = carTargetTraces(plans, ctx('charger'))
        const weekly = traces.find(t => t.name === 'Weekly target')!
        const override = traces.find(t => t.name === 'Day override')!
        expect(weekly.x).toEqual([plotTime('2026-12-08T17:00:00+00:00')])
        expect(override.y).toEqual([100])
        expect(weekly.marker).not.toEqual(override.marker)
        // Not in the charge level's colour, and not a line like it.
        expect(weekly.marker!.color).not.toBe(COLORS.home)
        expect(weekly.mode).toBe('markers')
        // Hover: the source, and for the top-off that it comes just before.
        expect(weekly.customdata).toEqual(['Weekly target'])
        expect(override.customdata![0]).toContain('Day override')
        expect(override.customdata![0]).toContain('above the 90 % limit')
        // Above the limit: the limit as a reference.
        expect(traces.find(t => t.name === 'Charge limit')!.y).toContain(90)
        expect(weekly.marker!.symbol).toBe('diamond-open')
        expect(override.marker!.symbol).toBe('diamond')
    })

    it('show no limit without a target above it, and nothing out of range', () => {
      const atLimit = { ...plans, car_targets: plans.car_targets.slice(0, 1) }
      expect(names(carTargetTraces(atLimit, ctx('charger')))).toEqual(['Weekly target'])
      const outside = { ...plans, car_targets: plans.car_targets.slice(2) }
      expect(carTargetTraces(outside, ctx('charger'))).toEqual([])
    })
  })

  it('draw the forecast of an uncontrolled load as its plan, labelled "plan"', () => {
    const tv = data({
      columns: ['kw', 'forecast_kw', 'price'],
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0.3 }]),
        plan([{ t: '2026-12-08T12:00:00+00:00', forecast_kw: 0.5 }, { t: '2026-12-08T12:15:00+00:00', forecast_kw: 0.6 }]),
        outlook([{ t: '2026-12-08T18:00:00+00:00', hours: 1, forecast_kw: 0.7 }]),
      ],
    })
    // The forecast is the plan: no chip of its own, nothing to switch.
    expect(chips(tv, seriesFor('consumer'), {}).map(c => c.key)).toEqual(['price'])
    const { traces, layout } = buildTimeline(tv, seriesFor('consumer'), {}, ctx('consumer'))
    const plan_ = traces.find(t => t.name === 'Expected (not controlled)')!
    expect(plan_.y).toEqual([0.5, 0.6, 0.6])
    expect(plan_.line!.color).toBe('rgba(98,80,214,0.5)')   // an appliance's colour
    expect(plan_.hovertemplate).toContain('Expected (not controlled)')
    const ahead = traces.find(t => t.name === 'Expected outlook (not controlled)')!
    expect(ahead.y).toEqual([0.7])
    expect(ahead.hovertemplate).toContain('Expected (not controlled), estimated prices')
    expect(traces.some(t => t.name === 'Outlook')).toBe(false)
    expect(traces.some(t => t.name === 'Expected consumption')).toBe(false)
    const texts = (layout.annotations as { text: string }[]).map(a => a.text)
    expect(texts).toContain('plan')
    expect(texts).not.toContain('ahead')
  })

  it('keep the plan of a controlled load and its forecast as an optional line', () => {
    const tv = data({
      columns: ['kw', 'forecast_kw', 'price'],
      segments: [
        past([{ t: '2026-12-08T12:00:00+00:00', kw: 0.3 }]),
        plan([{ t: '2026-12-08T12:00:00+00:00', kw: 1, forecast_kw: 0.5 }]),
      ],
    })
    expect(defaultChips(tv, seriesFor('consumer')).forecast).toBe(false)
    expect(chips(tv, seriesFor('consumer'), {}).map(c => c.key)).toEqual(['forecast', 'price'])
    const off = buildTimeline(tv, seriesFor('consumer'), {}, ctx('consumer')).traces
    expect(names(off)).toContain('Plan')
    expect(names(off)).not.toContain('Expected consumption')
    expect(names(off)).not.toContain('Expected (not controlled)')
    const on = buildTimeline(tv, seriesFor('consumer'), { forecast: true }, ctx('consumer')).traces
    expect(on.find(t => t.name === 'Expected consumption')!.y).toEqual([0.5, 0.5])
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

// ── a group: lanes on one time axis ──

/** A group of two batteries: their timelines (without price) and the group's. */
function group() {
  const a = data({ device_id: 'a', columns: ['kw', 'soc_pct'] })
  const b = data({ device_id: 'b', columns: ['kw', 'soc_pct'] })
  for (const t of [a, b]) for (const s of t.segments) for (const r of s.rows) { delete r.price; delete r.price_source }
  const g = data({ device_id: null })
  for (const s of g.segments) for (const r of s.rows) r.parts = { a: (r.kw ?? 0) / 2, b: (r.kw ?? 0) / 2 }
  return { a, b, g }
}
const parts = [{ id: 'a', label: 'A', color: '#2a78d6' }, { id: 'b', label: 'B', color: '#eb6834' }]
function lanes(): Lane[] {
  const { a, b, g } = group()
  return [
    { key: 'combined', title: 'Combined', data: g, descriptors: COMBINED, ctx: { ...ctx('battery'), parts } },
    { key: 'a', title: 'A', to: '/devices/a', data: a, descriptors: laneSeries('battery'), ctx: { ...ctx('battery'), color: parts[0].color } },
    { key: 'b', title: 'B', to: '/devices/b', data: b, descriptors: laneSeries('battery'), ctx: { ...ctx('battery'), color: parts[1].color } },
  ]
}

describe('lanes', () => {
  it('stack the lanes from the top, the price strip once at the bottom, and grow with them', () => {
    const one = laneLayout(1, true, false)
    const three = laneLayout(3, true, true)
    expect(three.lanes).toHaveLength(3)
    expect(three.lanes[0][1]).toBe(1)
    for (let i = 1; i < 3; i++) expect(three.lanes[i][1]).toBeLessThan(three.lanes[i - 1][0])
    expect(three.price![0]).toBe(0)
    expect(three.price![1]).toBeLessThan(three.lanes[2][0])
    expect(three.height).toBeGreaterThan(one.height)
    expect(laneLayout(4, true, true).height - three.height).toBe(laneLayout(5, true, true).height - laneLayout(4, true, true).height)
    expect(laneLayout(2, false, true).price).toBeNull()
  })

  it('give each lane its own axes, share the time axis and draw the price once', () => {
    const { g } = group()
    const { traces, layout } = buildLanes(lanes(), { data: g, descriptor: price }, {}, COLORS)
    // Three lanes: power and % per lane (y … y6), the price on y7.
    for (const k of ['yaxis', 'yaxis2', 'yaxis3', 'yaxis4', 'yaxis5', 'yaxis6', 'yaxis7']) expect(layout[k]).toBeDefined()
    expect((layout.yaxis4 as { overlaying: string }).overlaying).toBe('y3')
    expect(names(traces.filter(t => t.yaxis === 'y7'))).toEqual(['Paid', 'Day-ahead price', 'Estimated price'])
    expect(traces.filter(t => /price|Paid/i.test(t.name ?? '')).every(t => t.yaxis === 'y7')).toBe(true)
    expect((layout.xaxis as { anchor: string }).anchor).toBe('y7')
    expect((layout.annotations as { text: string }[]).filter(a => a.text.startsWith('Price')).length).toBe(1)
    // Each lane's title opens the device's page.
    const titles = (layout.annotations as { text: string }[]).map(a => a.text)
    expect(titles).toContain('Combined')
    expect(titles).toContain('<a href="#/devices/a" target="_self">A ›</a>')
    expect(layout.height).toBe(laneLayout(3, true, true).height)
  })

  it('keep one colour per device in the Combined lane and in its own lane', () => {
    const { traces } = buildLanes(lanes(), null, {}, COLORS)
    for (const p of parts) {
      const own = traces.find(t => t.name === 'Measured' && t.line?.color === lineStyle('measured', p.color).line!.color)
      expect(own).toBeDefined()
      const stacked = traces.filter(t => t.name === p.label && t.yaxis === 'y')
      expect(stacked.length).toBeGreaterThan(0)
      expect(stacked[0].line!.color).toBe(lineStyle('measured', p.color).line!.color)
    }
    // Charging stacks up, giving back down, each part of time in its own stack.
    const groups = new Set(traces.filter(t => t.stackgroup).map(t => t.stackgroup))
    expect(groups).toEqual(new Set(['past+', 'plan+', 'plan-']))
  })
})

describe('layers per type', () => {
  it('list each type\'s layers in one table, the price drawn once outside it', () => {
    expect(laneSeries('battery').map(d => d.key)).toEqual(['power', 'intended', 'soc'])
    expect(laneSeries('vehicle').map(d => d.key)).toEqual(['power', 'intended', 'car_soc'])
    expect(laneSeries('thermal_load').map(d => d.key)).toEqual(['power', 'intended', 'value', 'forecast'])
    expect(laneSeries('pv').map(d => d.key)).toEqual(['power', 'intended', 'pv_forecast'])
    expect(laneSeries('meter').map(d => d.key)).toEqual(['power', 'intended'])
    expect(laneSeries('consumer').map(d => d.key)).toEqual(['power', 'intended', 'forecast'])
    expect(seriesFor('battery').at(-1)).toBe(price)
    // Power always; the device's own level on; plan vs. measured and expected consumption on demand.
    for (const list of Object.values(LAYERS)) {
      for (const d of list) expect(d.defaultOn(data())).toBe(!['forecast'].includes(d.key))
    }
    expect(laneSeries('battery')[1].defaultOn(data())).toBe(false)
  })

  it('switch a layer in every lane that has it with one chip', () => {
    const { g } = group()
    const all = lanes()
    const c = laneChips(all, { data: g, descriptor: price }, {})
    expect(c.map(x => x.key)).toEqual(['soc', 'price'])
    const withSoc = buildLanes(all, null, {}, COLORS)
    expect(withSoc.traces.filter(t => t.name === 'State of charge').map(t => t.yaxis)).toEqual(['y2', 'y4', 'y6'])
    const off = buildLanes(all, null, { soc: false }, COLORS)
    expect(off.traces.filter(t => t.name === 'State of charge')).toEqual([])
    expect(off.layout.yaxis2).toBeUndefined()
  })
})

describe('many devices', () => {
  it('open the lanes with the most energy, in their own order, and all on request', () => {
    const many = Array.from({ length: 8 }, (_, i) => {
      const d = data({ device_id: `d${i}` })
      for (const s of d.segments) for (const r of s.rows) r.kw = i === 3 ? 0 : (r.kw ?? 0) * (i + 1)
      return { key: `d${i}`, data: d }
    })
    const open = visibleLanes(many, false)
    expect(open).toHaveLength(MAX_LANES)
    expect(open.map(l => l.key)).toEqual(['d1', 'd2', 'd4', 'd5', 'd6', 'd7'])
    expect(visibleLanes(many, true)).toHaveLength(8)
    expect(visibleLanes(many.slice(0, MAX_LANES), false)).toHaveLength(MAX_LANES)
  })
})

describe('the on/off cycle of a device that runs and pauses', () => {
  const cycle = {
    on: true, since: '2026-12-08T11:15:00+00:00', minutes: 55, until: '2026-12-08T13:00:00+00:00',
    end: { p25: '2026-12-08T12:25:00+00:00', p50: '2026-12-08T12:40:00+00:00', p75: '2026-12-08T12:55:00+00:00' },
    next_start: null, run_min: null,
  }
  const hp = (extra: Partial<TimelineData> = {}) => data({
    device_id: 'hp',
    columns: ['kw', 'forecast_kw', 'cycle_hold', 'cycle_on', 'price'],
    segments: [
      past([{ t: '2026-12-08T12:00:00+00:00', kw: 3 }]),
      plan([
        { t: '2026-12-08T12:00:00+00:00', forecast_kw: 2.9, cycle_hold: 0.72, cycle_on: 0.8 },
        { t: '2026-12-08T12:15:00+00:00', forecast_kw: 2.3, cycle_hold: 0.3, cycle_on: 0.4 },
        { t: '2026-12-08T12:30:00+00:00', forecast_kw: 1.2 },
      ]),
    ],
    cycle,
    ...extra,
  })
  const marked = (layout: Record<string, unknown>) => ({
    labels: (layout.annotations as { text: string }[]).map(a => a.text).filter(t => t.startsWith('likely')),
    dashed: (layout.shapes as { line?: { dash?: string } }[]).filter(s => s.line?.dash === 'dash'),
  })

  it('mark the corrected window and the likely stop, and name the cycle in the crosshair', () => {
    const { traces, layout } = buildTimeline(hp(), seriesFor('consumer'), {}, ctx('consumer'))
    const expected = traces.find(t => t.name === 'Expected (not controlled)')!
    // The line keeps the values the plan uses.
    expect(expected.y).toEqual([2.9, 2.3, 1.2, 1.2])
    expect(expected.customdata).toEqual([
      '<br>on/off cycle: 72 % likely still running', '<br>on/off cycle: 60 % likely paused', '', ''])
    expect(expected.hovertemplate).toContain('%{customdata}')
    const { labels, dashed } = marked(layout)
    expect(labels).toHaveLength(1)
    expect(dashed).toHaveLength(1)
    const tint = (layout.shapes as { x1?: string }[]).filter(s => s.x1 === plotTime(cycle.until))
    expect(tint).toHaveLength(1)
  })

  it('show nothing of it without a cycle in use', () => {
    const { traces, layout } = buildTimeline(hp({ cycle: null }), seriesFor('consumer'), {}, ctx('consumer'))
    expect(traces.find(t => t.name === 'Expected (not controlled)')!.customdata).toEqual(['', '', '', ''])
    expect(marked(layout)).toEqual({ labels: [], dashed: [] })
  })

  it('mark it in the lane of its device in a group, not in the Combined lane', () => {
    const { g } = group()
    const lanes_: Lane[] = [
      { key: 'combined', title: 'Combined', data: g, descriptors: COMBINED, ctx: { ...ctx('consumer'), parts } },
      { key: 'hp', title: 'HP', data: hp(), descriptors: laneSeries('consumer'), ctx: { ...ctx('consumer'), color: parts[1].color } },
    ]
    const { layout } = buildLanes(lanes_, null, {}, COLORS)
    const frame = laneLayout(2, false, true)
    const { dashed } = marked(layout)
    expect(dashed).toHaveLength(1)
    expect(dashed[0]).toMatchObject({ y0: frame.lanes[1][0], y1: frame.lanes[1][1] })
  })
})
