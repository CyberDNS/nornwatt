import { describe, expect, it } from 'vitest'
import type { TariffEntry } from './useConfig'
import { resolveTariff, tariffDirection } from './useConfig'

const tariffs: TariffEntry[] = [
  { id: 'household', direction: 'import' },
  { id: 'heatpump', direction: 'import' },
  { id: 'feed_in', direction: 'export' },
]
const devices = [
  { id: 'grid', category: 'meter', import_tariff: 'household', export_tariff: 'feed_in' },
  { id: 'house', category: 'meter', metered_by: 'grid', default: true },
  { id: 'hp_meter', category: 'meter', metered_by: 'grid', import_tariff: 'heatpump' },
  { id: 'heatpump', category: 'consumer', metered_by: 'hp_meter' },
  { id: 'car', category: 'charger' },
  { id: 'sauna', category: 'consumer', import_tariff: 'heatpump' },
]

describe('resolveTariff (mirrors core/tariff_resolution.py)', () => {
  it('takes the tariff of the meter a device is behind', () => {
    expect(resolveTariff(devices, tariffs, 'heatpump', 'import')).toBe('heatpump')
    expect(resolveTariff(devices, tariffs, 'heatpump', 'export')).toBe('feed_in')
  })
  it('bills devices outside the tree on the default meter', () => {
    expect(resolveTariff(devices, tariffs, 'car', 'import')).toBe('household')
    expect(resolveTariff(devices, tariffs, null, 'import')).toBe('household')
  })
  it('lets a device override', () => {
    expect(resolveTariff(devices, tariffs, 'sauna', 'import')).toBe('heatpump')
  })
  it('without meters takes the first tariff of the direction', () => {
    expect(resolveTariff([{ id: 'car', category: 'charger' }], tariffs, 'car', 'export')).toBe('feed_in')
  })
  it('reads the direction of a tariff', () => {
    expect(tariffDirection({ direction: 'export' })).toBe('export')
    expect(tariffDirection({})).toBe('import')
  })
})
