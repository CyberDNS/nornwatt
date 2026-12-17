import { describe, expect, it } from 'vitest'
import { expectedNote } from './expected'

const now = new Date(2026, 11, 17, 17, 30)
const at = (d: number, h: number, m = 0) => new Date(2026, 11, d, h, m).toISOString()

describe('expectedNote', () => {
  it('says when the car is expected and how likely', () => {
    expect(expectedNote({ charger_id: 'cp', from: at(18, 17, 40), soc_pct: 40, probability: 0.82,
      target_soc_pct: 80, target_by: at(19, 7), basis: 'habits',
      skipped: [{ at: at(17, 18), soc_pct: 55, probability: 0.4 }] }, null, now))
      .toBe('Not plugged in, probably not plugged in tonight (40 %), expected tomorrow 17:40 (82 % likely), '
        + 'with about 40 %. Nothing is charged until it is really plugged in.')
  })

  it('names the assumption without learned habits and the override', () => {
    expect(expectedNote({ charger_id: 'cp', from: at(17, 17, 45), soc_pct: 66, probability: null,
      target_soc_pct: 100, target_by: at(18, 6), basis: 'assumed' }, null, now))
      .toMatch(/^Not plugged in: assumed plugged in from 17:45 with its 66 % \(no learned driving habits/)
    expect(expectedNote({ charger_id: 'cp', from: at(17, 18), soc_pct: 55, probability: 0.21,
      target_soc_pct: 100, target_by: at(18, 6), basis: 'override' }, null, now))
      .toMatch(/^Not plugged in, counted on from 18:00 for the day override \(by its habits only 21 % likely\)/)
  })

  it('says why there is no plan', () => {
    expect(expectedNote(null, { reason: 'unlikely', evenings: [{ at: at(17, 18), soc_pct: 80, probability: 0.2 }] }, now))
      .toBe('Not plugged in, probably not plugged in tonight (20 %) nor on the other evenings the plan reaches: nothing planned.')
    expect(expectedNote(null, { reason: 'charger_claimed', by: 'ev2' }, now, () => 'Zoe'))
      .toBe('Not plugged in: Zoe is expected at its charger first.')
    expect(expectedNote(null, null, now)).toBeNull()
  })
})
