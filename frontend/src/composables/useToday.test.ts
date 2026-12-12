import { describe, expect, it } from 'vitest'
import { savingWindows, tariffRow } from './useToday'

describe('today in figures', () => {
  it('takes today, 3 and 7 days from the figures the Savings page shows', () => {
    const figures = [{ days: 1, saved: 0.4 }, { days: 3, saved: -1.2 }, { days: 7, saved: 3.5 }]
    expect(savingWindows(figures)).toEqual([
      { days: 1, saving: 0.4 },
      { days: 3, saving: -1.2 },
      { days: 7, saving: 3.5 },
    ])
    expect(savingWindows([])[0]).toEqual({ days: 1, saving: null })
  })

  it('names a tariff once and its devices only when they are not its name', () => {
    expect(tariffRow({ label: 'Heatpump', devices: ['Heat Pump'] })).toEqual({ title: 'Heatpump tariff', sub: null })
    expect(tariffRow({ label: 'heat-pump', devices: ['Heat pump'] }).sub).toBeNull()
    expect(tariffRow({ label: 'Household', devices: [] })).toEqual({ title: 'Household tariff', sub: null })
    expect(tariffRow({ label: 'Night', devices: ['Heat Pump'] })).toEqual({ title: 'Night tariff', sub: 'for Heat Pump' })
    expect(tariffRow({ label: 'Heatpump', devices: ['Heat Pump', 'Boiler'] }).sub).toBe('for Heat Pump, Boiler')
  })
})
