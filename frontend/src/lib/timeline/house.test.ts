import type { Row, TimelineData } from './types'
import { describe, expect, it } from 'vitest'
import { buildLanes } from './build'
import { houseLanes, housePrice, priceNote, stackTraces, housePart } from './series'

const COLORS = {
  solar: '#b86e00', battery: '#2a78d6', import: '#e34948', export: '#e87ba4', home: '#6250d6',
  car: '#1baf7a', heating: '#eb6834', importAlt: '#a3302f', saving: '#008300', neutral: '#8b93a7',
}

function house(rows: Partial<Row>[], extra: Partial<TimelineData> = {}): TimelineData {
  const full = (r: Partial<Row>, k: number): Row => ({ t: new Date(Date.UTC(2026, 11, 8, 12, 15 * k)).toISOString(),
    solar_kw: 0, household_kw: 1, heating_cooling_kw: 0, mobility_kw: 0, battery_kw: 0, soc_pct: null,
    import_kw: 1, export_kw: 0, price: 0.2, price_source: 'day_ahead', ...r })
  return {
    device_id: null, view: 'short', now: '2026-12-08T12:00:00+00:00', start: '2026-12-08T00:00:00+00:00',
    end: '2026-12-08T13:00:00+00:00', plan_end: '2026-12-08T13:00:00+00:00', outlook_end: null, derived: false,
    tariff: { id: 'spot', label: 'Spot', variable: true }, band: null, car_target: null,
    columns: ['solar_kw', 'household_kw', 'battery_kw', 'soc_pct', 'import_kw', 'price'],
    segments: [{ kind: 'plan', start: '2026-12-08T12:00:00+00:00', end: '2026-12-08T13:00:00+00:00', step_minutes: 15,
      rows: rows.map(full) }],
    tariffs: [{ id: 'spot', label: 'Spot', default: true, variable: true, devices: [] }],
    ...extra,
  }
}

const keys = (d: TimelineData) => houseLanes(d).map(l => l.key)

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
    expect(Math.max(...solar.y)).toBe(2)
    // The grid is a layer that is off at first.
    expect(traces.some(t => t.name === 'From the grid')).toBe(false)
  })

  it('draws the battery charging up and discharging down', () => {
    const traces = stackTraces(full, [housePart.charge(COLORS), housePart.discharge(COLORS, -1)], 'battery')
    const up = traces.find(t => t.name === 'Battery charging')!
    const down = traces.find(t => t.name === 'Battery discharging')!
    expect(Math.max(...up.y)).toBe(1)
    expect(Math.min(...down.y)).toBe(-1)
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
