import type { Status, StatusDevice } from '../api'
import { describe, expect, it } from 'vitest'
import { barFigures, runningNow, stripKey, stripNotices } from './nowBar'

const dev = (device_id: string, category: string, power_w: number | null, more: Partial<StatusDevice> = {}): StatusDevice =>
  ({ device_id, label: device_id, category, power_w, available: true, ...more })
const status = (devices: StatusDevice[], grid: number, more: Partial<Status> = {}): Status =>
  ({ timestamp: '2027-01-02T10:00:00Z', grid_power_w: grid, current_price_per_kwh: 0.276, devices, ledger: [], ...more } as Status)
const words = (s: Status) => barFigures(s).map(f => `${f.id}:${f.value}:${f.word}:${f.group ?? '-'}`)

describe('barFigures', () => {
  it('at rest: the batteries show their charge level, the grid "from grid"', () => {
    const s = status([dev('pv', 'pv', 0), dev('bat', 'battery', 0, { soc_pct: 99 }), dev('hp', 'thermal_load', 3900)], 3900)
    expect(words(s)).toEqual([
      'price:27.6 ct:price:-', 'house:3.9 kW:house:-', 'solar:0 W:solar:-', 'battery:99 %:battery:-', 'grid:3.9 kW:from grid:-',
    ])
  })
  it('charging batteries and producing solar have their colour and "to batteries"', () => {
    const s = status([dev('pv', 'pv', -4000), dev('b1', 'battery', 1800), dev('b2', 'battery', 1800)], 0)
    expect(words(s)).toEqual([
      'price:27.6 ct:price:-', 'house:400 W:house:-', 'solar:4.0 kW:solar:solar', 'battery:3.6 kW:to batteries:battery', 'grid:0 W:from grid:-',
    ])
  })
  it('one battery that discharges says "from battery"; export says "to grid"', () => {
    const s = status([dev('pv', 'pv', -3000), dev('bat', 'battery', -500)], -2000)
    const f = barFigures(s)
    expect(f.find(x => x.id === 'battery')?.word).toBe('from battery')
    expect(f.find(x => x.id === 'grid')?.word).toBe('to grid')
    expect(f.find(x => x.id === 'house')?.value).toBe('1.5 kW')
  })
  it('just at the idle limit a battery is at rest', () => {
    const s = status([dev('bat', 'battery', 10, { soc_pct: 50 })], 0)
    expect(barFigures(s).find(x => x.id === 'battery')?.value).toBe('50 %')
  })
  it('the house includes a charging car', () => {
    const s = status([dev('wb', 'charger', 11000), dev('hp', 'thermal_load', 500)], 11500)
    expect(barFigures(s).find(x => x.id === 'house')?.value).toBe('11.5 kW')
  })
  it('a house without solar and batteries has no place for them', () => {
    const s = status([dev('hp', 'thermal_load', 800)], 800)
    expect(barFigures(s).map(f => f.id)).toEqual(['price', 'house', 'grid'])
  })
  it('no status: nothing', () => {
    expect(barFigures(null)).toEqual([])
  })
})

describe('runningNow', () => {
  it('the largest first, baseline as "Everything else", charging batteries and cars in their group', () => {
    const s = status([
      dev('pv', 'pv', -2000), dev('grid', 'meter', 900),
      dev('base', 'consumer', 250, { calculated_from: { meters: [], solar: [], batteries: [], taken_off: [] } }),
      dev('tv', 'consumer', 211), dev('bat', 'battery', 1200), dev('wb', 'charger', 7400),
      dev('plug', 'switch', 40, { controls: ['tv'] }), dev('idle', 'consumer', 5),
      dev('fridge', 'consumer', null, { is_virtual: true, forecast_power_w: 60 }),
    ], 900)
    const rows = runningNow(s, [{ vehicle_id: 'car1', label: 'Family car', charger_id: 'wb', connected: true }], [])
    expect(rows.map(r => [r.label, r.powerW, r.group, r.estimated])).toEqual([
      ['Family car', 7400, 'car', false],
      ['bat', 1200, 'battery', false],
      ['Everything else', 250, null, false],
      ['tv', 211, null, false],
      ['fridge', 60, null, true],
    ])
    expect(rows[0].to).toBe('/cars/car1')
  })
  it('a discharging battery does not draw power; a guest car is named so', () => {
    const s = status([dev('bat', 'battery', -800), dev('wb', 'charger', 3000)], 0)
    const rows = runningNow(s, [], [{ charger_id: 'wb', label: 'Wallbox', session: { guest: true } }])
    expect(rows.map(r => [r.label, r.colorId])).toEqual([['Guest car', 'guest']])
  })
})

describe('stripNotices', () => {
  const w = { id: 'alert:a:1', tone: 'warning' as const }
  it('a closed warning stays away; a new one shows', () => {
    const closed = new Set([stripKey(w)])
    expect(stripNotices([w], closed)).toEqual([])
    const fresh = { id: 'alert:b:2', tone: 'warning' as const }
    expect(stripNotices([w, fresh], closed)).toEqual([fresh])
  })
  it('a closed warning that became critical shows again', () => {
    const closed = new Set([stripKey(w)])
    const critical = { ...w, tone: 'danger' as const }
    expect(stripNotices([critical], closed)).toEqual([critical])
  })
  it('the same alert coming back later is a new one', () => {
    const closed = new Set([stripKey(w)])
    expect(stripNotices([{ id: 'alert:a:9', tone: 'warning' as const }], closed)).toHaveLength(1)
  })
})
