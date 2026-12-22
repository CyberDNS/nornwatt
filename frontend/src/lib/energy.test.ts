import { describe, expect, it } from 'vitest'
import { ENERGY_WORDS, energyLine, energyWords } from './energy'

describe('energy in the words of the device', () => {
  it('names the directions of each kind of device', () => {
    expect(energyWords('battery')).toEqual(['Charged', 'Discharged'])
    expect(energyWords('pv')).toEqual([null, 'Produced'])
    expect(energyWords(null)).toEqual(['Consumed', null])
    expect(ENERGY_WORDS.meter).toEqual(['Imported', 'Exported'])
  })

  it('makes one line, with the peak for a device of one direction', () => {
    expect(energyLine('switch', { in_kwh: 1.24, out_kwh: 0, peak_w: 2100 })).toBe('consumed 1.24 kWh · peak 2.10 kW')
    expect(energyLine('battery', { in_kwh: 1.2, out_kwh: 0.84, peak_w: 3000 })).toBe('charged 1.20 kWh · discharged 0.84 kWh')
    expect(energyLine('pv', { in_kwh: 0, out_kwh: 5, peak_w: 0 })).toBe('produced 5.00 kWh')
    expect(energyLine('pv', null)).toBeNull()
  })
})
