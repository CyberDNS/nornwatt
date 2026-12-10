import { describe, expect, it } from 'vitest'
import { savingWindows, tariffRow } from './useToday'

describe('today in figures', () => {
  it('sums the saving of the last 3, 7 and 30 local days, today included', () => {
    const today = new Date(2026, 11, 9, 15, 0)
    const day = (d: number, real: number) => ({ start: new Date(2026, 11, d).toISOString(), real })
    const buckets = [day(9, 1), day(8, 2), day(7, 4), day(6, 8), day(3, 16), day(2, 32), day(1, 64)]
    expect(savingWindows(buckets, today)).toEqual([
      { days: 3, saving: 7 },
      { days: 7, saving: 31 },
      { days: 30, saving: 127 },
    ])
    expect(savingWindows([], today)[0]).toEqual({ days: 3, saving: null })
  })

  it('names a tariff once and its devices only when they are not its name', () => {
    expect(tariffRow({ label: 'Heatpump', devices: ['Heat Pump'] })).toEqual({ title: 'Heatpump tariff', sub: null })
    expect(tariffRow({ label: 'heat-pump', devices: ['Heat pump'] }).sub).toBeNull()
    expect(tariffRow({ label: 'Household', devices: [] })).toEqual({ title: 'Household tariff', sub: null })
    expect(tariffRow({ label: 'Night', devices: ['Heat Pump'] })).toEqual({ title: 'Night tariff', sub: 'for Heat Pump' })
    expect(tariffRow({ label: 'Heatpump', devices: ['Heat Pump', 'Boiler'] }).sub).toBe('for Heat Pump, Boiler')
  })
})
