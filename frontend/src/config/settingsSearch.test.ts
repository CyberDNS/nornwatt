import type { ConfigFile, ConfigSchema } from '../api'
import { describe, expect, it } from 'vitest'
import { search, searchIndex } from './settingsSearch'

const schema = {
  sections: [{ name: 'optimizer', title: 'Planning', fields: { horizon_hours: { label: 'Planning horizon (h)' }, old: { label: 'Old', legacy: true } } }],
  categories: [{ category: 'battery', title: 'Battery', required_capabilities: ['soc_pct'], params: {
    capacity_kwh: { label: 'Usable capacity (kWh)' }, purchase_price: { label: 'Purchase price', group: 'costs' }, standby_w: { label: 'Standby', advanced: true } } }],
  capabilities: [{ capability: 'soc_pct', title: 'Charge level' }],
  plugins: [{ type: 'x', title: 'X', bindable: ['soc_pct'] }, { type: 'modbus', title: 'Modbus', settings: { host: { label: 'Host' } } }],
} as unknown as ConfigSchema
const file = { devices: [{ id: 'sma', label: 'SMA', category: 'battery', type: 'modbus' }, { id: 'zen', label: 'Zendure', category: 'battery', type: 'x' }] } as unknown as ConfigFile
const index = searchIndex(schema, file)

describe('settings search', () => {
  it('opens the card a device setting is on', () => {
    expect(search(index, 'price sma')[0]).toMatchObject({ title: 'Purchase price', where: 'SMA · Costs', to: { query: { device: 'sma', section: 'costs', field: 'purchase_price' } } })
    expect(search(index, 'standby zendure')[0].to.query?.section).toBe('expert')
    expect(search(index, 'charge level').map(h => h.where)).toEqual(['Zendure · Sensors'])
    expect(search(index, 'host')[0].to.query?.section).toBe('connection')
  })
  it('finds pages and their settings, also by the config.yaml key', () => {
    expect(search(index, 'horizon_hours')[0]).toMatchObject({ title: 'Planning horizon', to: { path: '/settings/planning', query: { field: 'horizon_hours' } } })
    expect(search(index, 'backup')[0].to.path).toBe('/settings/backup')
  })
  it('needs every word, and offers nothing old or without a query', () => {
    expect(search(index, 'capacity banana')).toEqual([])
    expect(search(index, 'old').map(h => h.title)).not.toContain('Old')
    expect(search(index, '  ')).toEqual([])
  })
})
