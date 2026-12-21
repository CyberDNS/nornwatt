import type { Row, TimelineData } from './types'
import { describe, expect, it } from 'vitest'
import { buildLanes, laneChips } from './build'
import { houseLanes, housePrice, planLanes, priceEstimateNote, priceNote, priceRange, stackTraces, housePart } from './series'

const COLORS = {
  solar: '#b86e00', battery: '#2a78d6', import: '#e34948', export: '#e87ba4', home: '#6250d6',
  car: '#1baf7a', heating: '#eb6834', importAlt: '#a3302f', saving: '#008300', neutral: '#8b93a7',
  soc: '#3d4a63', appliance: '#6250d6', gridImport: '#e34948', gridExport: '#e87ba4',
}

function house(rows: Partial<Row>[], extra: Partial<TimelineData> = {}): TimelineData {
  const full = (r: Partial<Row>, k: number): Row => ({ t: new Date(Date.UTC(2026, 11, 8, 12, 15 * k)).toISOString(),
    solar_kw: 0, household_kw: 1, heating_cooling_kw: 0, mobility_kw: 0, battery_kw: 0, soc_pct: null,
    import_kw: 1, export_kw: 0, price: 0.2, price_source: 'day_ahead', ...r })
  return {
    device_id: null, view: 'short', now: '2026-12-08T12:00:00+00:00', start: '2026-12-08T00:00:00+00:00',
    end: '2026-12-08T13:00:00+00:00', plan_end: '2026-12-08T13:00:00+00:00', outlook_end: null, derived: false,
    tariff: { id: 'spot', label: 'Spot', variable: true }, band: null, car_targets: [], car_charge_limit_pct: null,
    columns: ['solar_kw', 'household_kw', 'battery_kw', 'soc_pct', 'import_kw', 'price'],
    segments: [{ kind: 'plan', start: '2026-12-08T12:00:00+00:00', end: '2026-12-08T13:00:00+00:00', step_minutes: 15,
      rows: rows.map(full) }],
    tariffs: [{ id: 'spot', label: 'Spot', default: true, variable: true, devices: [] }],
    ...extra,
  }
}

const keys = (d: TimelineData) => houseLanes(d).map(l => l.key)

/** The values of a trace that are numbers. */
const ys = (t: { y?: (number | null | undefined)[] }) => (t.y ?? []).filter((v): v is number => v != null)

describe('house lanes', () => {
  const full = house([{ solar_kw: 2, battery_kw: 1, soc_pct: 50 }, { solar_kw: 1, battery_kw: -1, soc_pct: 48 }])
  const bare = house([{}, {}], { columns: ['household_kw', 'import_kw', 'price'] })

  it('has the consumption with solar and the battery, and leaves out a lane that would be empty', () => {
    expect(keys(full)).toEqual(['consumption', 'battery'])
    // No battery: the consumption alone.
    expect(keys(bare)).toEqual(['consumption'])
  })

  it('draws solar as a line over the consumption stacked by purpose', () => {
    const [lane] = houseLanes(full)
    const traces = lane.descriptors.flatMap(d => (d.available(full) && (d.always || d.defaultOn(full)) ? d.build(full, { category: null, colors: COLORS }) : []))
    expect(traces.filter(t => t.stackgroup).map(t => t.name)).toEqual(['Household'])
    const solar = traces.find(t => t.name === 'Solar')!
    expect(solar.stackgroup).toBeUndefined()
    expect(Math.max(...ys(solar))).toBe(2)
    // The grid is a layer that is off at first.
    expect(traces.some(t => t.name === 'From the grid')).toBe(false)
  })

  it('draws the battery charging up and discharging down', () => {
    const traces = stackTraces(full, [housePart.charge(COLORS), housePart.discharge(COLORS, -1)], 'battery')
    const up = traces.find(t => t.name === 'Battery charging')!
    const down = traces.find(t => t.name === 'Battery discharging')!
    expect(Math.max(...ys(up))).toBe(1)
    expect(Math.min(...ys(down))).toBe(-1)
    // The hover says how much, without the sign.
    expect(down.customdata).toContain(1)
  })

  it('stays within about 420 px on a phone', () => {
    {
      const lanes = houseLanes(full).map(l => ({ key: l.key, title: l.title, data: full, descriptors: l.descriptors,
        ctx: { category: null, colors: COLORS, stack: true }, px: l.px[1] }))
      const { height } = buildLanes(lanes, { data: full, descriptor: housePrice }, {}, COLORS, { stripPx: 50 })
      expect(height).toBeLessThanOrEqual(430)
    }
  })

  it('names the tariffs on the price strip, a fixed one with its price', () => {
    const d = house([{ prices: { hp: 0.178 } }, { prices: { hp: 0.178 } }], {
      tariffs: [{ id: 'spot', label: 'Spot', default: true, variable: true, devices: [] },
        { id: 'hp', label: 'Heat pump', default: false, variable: false, devices: ['Heat pump'] }],
    })
    expect(priceNote(d)).toBe('Spot · Heat pump 17.80 ct, fixed')
    // A fixed price is a figure, not a line.
    expect(housePrice.build(d, { category: null, colors: COLORS }).map(t => t.name)).not.toContain('Heat pump')
    const moving = house([{ prices: { hp: 0.1 } }, { prices: { hp: 0.3 } }], { tariffs: d.tariffs })
    expect(housePrice.build(moving, { category: null, colors: COLORS }).map(t => t.name)).toContain('Heat pump')
  })
})

describe('plan lanes', () => {
  const plain = house([{}, {}], { columns: ['household_kw', 'import_kw', 'price'] })
  const keysOf = (d: TimelineData, groups: Parameters<typeof planLanes>[1] = []) =>
    planLanes(d, groups).map(l => l.key)

  it('has a lane per kind of device the house has, even when it does nothing', () => {
    expect(keysOf(plain)).toEqual(['household'])
    expect(keysOf(plain, ['battery', 'heating'])).toEqual(['household', 'battery', 'heating'])
    expect(keysOf(plain, ['battery', 'cars', 'heating'])).toEqual(['household', 'battery', 'cars', 'heating'])
  })

  it('also has a lane for a kind that has data', () => {
    const car = house([{ mobility_kw: 11 }, {}], { columns: ['household_kw', 'mobility_kw', 'import_kw', 'price'] })
    expect(keysOf(car)).toEqual(['household', 'cars'])
  })

  it('counts nothing twice: the household lane has only the household', () => {
    const d = house([{ household_kw: 1, heating_cooling_kw: 2, mobility_kw: 11, battery_kw: 3, solar_kw: 4 }, {}])
    const [household] = planLanes(d, ['battery', 'cars', 'heating'])
    const traces = household.descriptors.find(s => s.key === 'household')!.build(d, { category: null, colors: COLORS })
    expect(traces.map(t => t.name)).toEqual(['Household'])
  })

  it('links a group lane to its page', () => {
    expect(planLanes(plain, ['cars'])[1].to).toBe('/cars')
  })
})

describe('price range', () => {
  const estimated = (r: Partial<Row>) => ({ price_source: 'estimated' as const, ...r })
  const ranged = house([{}, estimated({ price_low: 0.15, price_high: 0.25 }), estimated({ price_low: 0.16, price_high: 0.26 })],
    { tariff: { id: 'spot', label: 'Spot', variable: true, estimate: 'spot_forecast' } })
  const ctx = { category: null, colors: COLORS }

  it('shades where the learned forecast estimated the price: low and high, filled between', () => {
    expect(priceRange.available(ranged)).toBe(true)
    const traces = priceRange.build(ranged, ctx)
    expect(traces).toHaveLength(2)
    // A step per row, in ct/kWh.
    expect((traces[0].y as number[]).map(v => Math.round(v))).toEqual([15, 15, 16, 16])
    expect(traces[1].fill).toBe('tonexty')
  })

  it('has nothing without a learned forecast', () => {
    const plain = house([{}, estimated({}), estimated({})], { tariff: { id: 'spot', label: 'Spot', variable: true, estimate: 'weekly_mean' } })
    expect(priceRange.available(plain)).toBe(false)
    expect(laneChips([], { data: plain, descriptor: housePrice, under: [priceRange] }, {}).map(c => c.key)).not.toContain('price_range')
  })

  it('is a layer that switches off', () => {
    const lanes = houseLanes(ranged).map(l => ({ key: l.key, title: l.title, data: ranged, descriptors: l.descriptors, ctx }))
    const price = { data: ranged, descriptor: housePrice, under: [priceRange] }
    expect(laneChips(lanes, price, {}).find(c => c.key === 'price_range')?.on).toBe(true)
    const on = buildLanes(lanes, price, {}, COLORS).traces.filter(t => t.fill === 'tonexty')
    const off = buildLanes(lanes, price, { price_range: false }, COLORS).traces.filter(t => t.fill === 'tonexty')
    expect(on.length).toBeGreaterThan(off.length)
  })

  it('says how the dotted prices were estimated, in the words of the forecast', () => {
    expect(priceEstimateNote(ranged)).toContain('8 of 10 of its estimates landed inside the shaded range')
    const mean = house([{}, estimated({})], { tariff: { id: 'spot', label: 'Spot', variable: true, estimate: 'weekly_mean' } })
    expect(priceEstimateNote(mean)).toContain('mean of the last week')
    const unranged = house([{}, estimated({})], { tariff: { id: 'spot', label: 'Spot', variable: true, estimate: 'spot_forecast' } })
    expect(priceEstimateNote(unranged)).toBe('Dotted: estimated by the learned price forecast.')
    expect(priceEstimateNote(house([{}, {}]))).toBe('')
  })
})

describe('the on/off cycle', () => {
  it('is not drawn on the house timeline', () => {
    const t = house([{ heating_cooling_kw: 2 }, { heating_cooling_kw: 1 }],
      { columns: ['household_kw', 'heating_cooling_kw', 'import_kw', 'price'] })
    const lanes = houseLanes(t).map(l => ({ key: l.key, title: l.title, data: t, descriptors: l.descriptors,
      ctx: { category: null, colors: COLORS, stack: true } }))
    const { traces, layout } = buildLanes(lanes, { data: t, descriptor: housePrice }, {}, COLORS)
    expect((layout.annotations as { text: string }[]).some(a => a.text.startsWith('likely'))).toBe(false)
    expect((layout.shapes as { line?: { dash?: string } }[]).some(s => s.line?.dash === 'dash')).toBe(false)
    expect(traces.some(tr => tr.name === 'On/off cycle' || String(tr.hovertemplate ?? '').includes('on/off'))).toBe(false)
  })
})
