import { describe, expect, it } from 'vitest'
import { idChangeProblem, movedKinds } from './deviceId'

describe('idChangeProblem', () => {
  const used = ['battery', 'heater']
  it('takes a free id in the pattern', () => expect(idChangeProblem('radiator', 'heater', used)).toBeNull())
  it('takes a single letter', () => expect(idChangeProblem('a', 'heater', used)).toBeNull())
  it('refuses a digit first, upper case and a blank', () => {
    expect(idChangeProblem('1heater', 'heater', used)).toBe('pattern')
    expect(idChangeProblem('Heater', 'heater', used)).toBe('pattern')
    expect(idChangeProblem('my heater', 'heater', used)).toBe('pattern')
  })
  it('refuses the same id', () => expect(idChangeProblem('heater', 'heater', used)).toBe('same'))
  it("refuses another device's id", () => expect(idChangeProblem('battery', 'heater', used)).toBe('used'))
})

describe('movedKinds', () => {
  it('names the kinds in their order and leaves out unknown ones', () =>
    expect(movedKinds(['alerts', 'unknown', 'history', 'learned'])).toEqual(['history', 'learned', 'alerts']))
  it('is empty with nothing stored', () => expect(movedKinds([])).toEqual([]))
})
