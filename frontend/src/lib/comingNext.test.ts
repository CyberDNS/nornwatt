import { describe, expect, it } from 'vitest'
import { appliancesComingNext, batteriesComingNext, carsComingNext, comingNext, devicesComingNext } from './comingNext'

const NOW = new Date('2026-12-08T12:05:00Z')
const at = (h: number) => new Date(Date.UTC(2026, 11, 8, 12) + h * 3_600_000).toISOString()

/* eslint-disable @typescript-eslint/no-explicit-any */
function device(id: string, steps: [number, string, number?, string?][], extra: Record<string, any> = {}) {
  return { device_id: id, label: id, category: 'battery', ...extra,
    plan: { current_mode: steps[0][1], steps: steps.map(([h, mode, kw, reason]) => ({ ts: at(h), mode, planned_kw: kw ?? 0, reason: reason ?? null })) } }
}

describe('coming next', () => {
  it('lists every change of all devices in time order, with what changes and why', () => {
    const { items, more } = comingNext([
      device('Battery', [[0, 'idle'], [2, 'charge_from_pv', 3, 'Solar surplus'], [3, 'charge_from_pv', 2.5], [5, 'idle'], [8, 'discharge', -1.5]]),
      device('Car', [[0, 'idle'], [4, 'charge_from_grid', 11, 'Cheapest hours']], { category: 'vehicle', vehicle_id: 'car1', device_id: 'car1' }),
    ], NOW)
    // A change of mode within charging is not a change.
    expect(items.map(i => [i.label, i.text])).toEqual([
      ['Battery', 'starts charging from solar at 3.0 kW'],
      ['Car', 'starts charging from the grid at 11 kW'],
      ['Battery', 'stops charging'],
      ['Battery', 'starts discharging at 1.5 kW'],
    ])
    expect(items[0].reason).toBe('Solar surplus')
    expect(items[0].at.toISOString()).toBe(at(2))
    expect(items[1].to).toBe('/cars/car1')
    expect(items[0].to).toBe('/devices/Battery')
    expect(more).toBe(0)
  })

  it('leaves out what has started and what is beyond the hours', () => {
    const { items } = comingNext([device('Battery', [[-1, 'charge_from_grid', 2], [1, 'idle'], [30, 'discharge', -1]])], NOW)
    expect(items.map(i => i.text)).toEqual(['stops charging'])
  })

  it('keeps the first ones and counts the rest', () => {
    const steps: [number, string, number?][] = [[0, 'idle']]
    for (let h = 1; h < 20; h++) steps.push([h, h % 2 ? 'run' : 'idle', 1])
    const { items, more } = comingNext([device('Heat pump', steps, { category: 'thermal_load' })], NOW, 24, 10)
    expect(items).toHaveLength(10)
    expect(more).toBe(9)
  })

  it('has nothing when nothing changes', () => {
    expect(comingNext([device('Battery', [[0, 'idle'], [3, 'idle']])], NOW).items).toEqual([])
    expect(comingNext([], NOW).items).toEqual([])
  })

  it('for the cars page lists only the cars', () => {
    const car = (id: string, steps: [number, string, number?, string?][]) =>
      device(id, steps, { category: 'vehicle', vehicle_id: id, device_id: 'cp' })
    const battery = device('Battery', [[0, 'idle'], [1, 'charge_from_grid', 2]])
    expect(carsComingNext([battery], NOW).items).toEqual([])
    expect(carsComingNext([battery, car('car1', [[0, 'idle'], [3, 'idle']])], NOW).items).toEqual([])
    const { items } = carsComingNext([battery, car('car1', [[0, 'idle'], [2, 'charge_from_grid', 11, 'Cheapest hours']])], NOW)
    expect(items.map(i => [i.deviceId, i.text, i.to])).toEqual([['car1', 'starts charging from the grid at 11 kW', '/cars/car1']])
    expect(items[0].reason).toBe('Cheapest hours')
  })

  it('the batteries only: no car, nothing planned gives an empty list', () => {
    const car = device('Car', [[0, 'idle'], [2, 'charge_from_grid', 11]], { category: 'vehicle', vehicle_id: 'car1', device_id: 'cp' })
    const idle = device('Battery', [[0, 'idle'], [3, 'idle']])
    expect(batteriesComingNext([car], NOW).items).toEqual([])
    expect(batteriesComingNext([car, idle], NOW)).toEqual({ items: [], more: 0 })
    const { items } = batteriesComingNext([car, device('Battery', [[0, 'idle'], [1, 'charge_from_grid', 2, 'Cheap']]),
      device('Heat pump', [[0, 'idle'], [1, 'run', 2]], { category: 'heat_pump' })], NOW)
    expect(items.map(i => [i.deviceId, i.text, i.to, i.reason])).toEqual([
      ['Battery', 'starts charging from the grid at 2.0 kW', '/devices/Battery', 'Cheap'],
    ])
  })

  it('lists the appliances only', () => {
    const car = device('car1', [[0, 'idle'], [2, 'charge_from_grid', 11]], { category: 'vehicle', vehicle_id: 'car1', device_id: 'cp' })
    const battery = device('Battery', [[0, 'idle'], [1, 'charge_from_grid', 2]])
    const washer = device('washer', [[0, 'off'], [3, 'run', 2, 'Cheap hour']], { category: 'consumer' })
    const { items } = appliancesComingNext([battery, car, washer], ['washer'], NOW)
    expect(items.map(i => [i.deviceId, i.text])).toEqual([['washer', 'starts running at 2.0 kW']])
    expect(items[0].reason).toBe('Cheap hour')
    // A measured-only appliance has no plan: no entries.
    expect(appliancesComingNext([battery, car], ['tv'], NOW).items).toEqual([])
    expect(appliancesComingNext([washer], [], NOW).items).toEqual([])
  })
})

describe('coming next of chosen devices', () => {
  it('keeps heating and cooling changes, drops cars and batteries, and has nothing for a measured device', () => {
    const steps: [number, string, number?][] = [[0, 'idle'], [2, 'run', 1]]
    const { items } = devicesComingNext([
      device('Boiler', steps, { category: 'thermal_load' }),
      device('Cooler', steps, { category: 'thermal_load' }),
      device('Battery', [[0, 'idle'], [2, 'discharge', -1]]),
      device('Car', steps, { category: 'vehicle', vehicle_id: 'car1' }),
    ], ['Boiler', 'Cooler', 'Heat pump'], NOW)
    expect(items.map(i => i.label)).toEqual(['Boiler', 'Cooler'])
    expect(devicesComingNext([], ['Heat pump'], NOW).items).toEqual([])
  })
})
