import type { DashboardSource } from '../api'
import { describe, expect, it } from 'vitest'
import { missingOf, setupChange, startChoices } from './setup'

const NONE = { devices: [], tariffs: [] }
const grid: DashboardSource = { key: 'sensor.g', kind: 'grid', name: null, power: { entity: 'sensor.g_w' }, device_id: null,
  price: { import: 0.3, import_entity: null, export: 0.08, export_entity: null } }
const heat: DashboardSource = { ...grid, key: 'sensor.h', power: null, price: { import: 0.19, import_entity: null, export: null, export_entity: null } }
const solar: DashboardSource = { key: 'sensor.s', kind: 'solar', name: 'Roof', power: { entity: 'sensor.s_w', invert_sign: true }, device_id: null }
const battery: DashboardSource = { key: 'sensor.b', kind: 'battery', name: null, power: { entity: 'sensor.b_w' }, device_id: null, soc: 'sensor.b_soc', capacity_kwh: 7 }

describe('setup from the Energy dashboard', () => {
  it('starts with what can be read, one meter for the whole house', () => {
    const c = startChoices([heat, grid, solar, battery], NONE)
    expect(c.map(x => [x.name, x.add, x.role])).toEqual([
      ['Grid meter', false, 'part'], ['Grid meter 2', true, 'grid'], ['Roof', true, 'part'], ['Battery', true, 'part']])
  })
  it('proposes nothing of a kind that is set up already', () => {
    const c = startChoices([grid, solar, { ...battery, device_id: 'x' }], { devices: [{ id: 'm', category: 'meter' }, { id: 'x', category: 'battery' }], tariffs: [] })
    expect(c.map(x => x.add)).toEqual([false, true, false])
    expect(c[0].role).toBe('part')
  })
  it('asks for what the dashboard does not know', () => {
    const [b] = startChoices([battery], NONE)
    expect(missingOf(b)).toEqual(['Max charge power', 'Max discharge power'])
    expect(missingOf({ ...b, add: false })).toEqual([])
  })
  it('puts everything behind the main meter and takes the prices', () => {
    const c = startChoices([solar, battery, grid], NONE)
    Object.assign(c[1], { charge: 3, discharge: 2.5 })
    const { tariffs, devices } = setupChange(c, NONE, { efficiency: 'learned' })
    expect(tariffs).toEqual([
      { id: 'electricity', type: 'flat_rate', settings: { price_per_kwh: 0.3 } },
      { id: 'feed_in', type: 'flat_rate', settings: { price_per_kwh: 0.08, direction: 'export' } }])
    expect(devices.map(d => [d.id, d.metered_by])).toEqual([['grid_meter', null], ['roof', 'grid_meter'], ['battery', 'grid_meter']])
    expect(devices[0]).toMatchObject({ import_tariff: 'electricity', export_tariff: 'feed_in' })
    expect(devices[2]).toMatchObject({ control: 'observe', params: { efficiency: 'learned', capacity_kwh: 7, max_charge_kw: 3, max_discharge_kw: 2.5 } })
  })
  it('uses the meter that is there, and no id twice', () => {
    const existing = { devices: [{ id: 'main', category: 'meter' }, { id: 'roof', category: 'consumer' }], tariffs: [] }
    const { devices } = setupChange(startChoices([solar], existing), existing, {})
    expect(devices[0]).toMatchObject({ id: 'roof_2', metered_by: 'main' })
  })
})
