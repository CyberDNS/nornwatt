import { describe, expect, it } from 'vitest'
import type { LevelStep, Levels } from './levels'
import { hoverText, levelsShown, spanWords, splitSigns, startNote } from './levels'

const step = (id: string, label: string, saved: number[], extra: Partial<LevelStep> = {}): LevelStep => ({
  id, name: label, label, from: 'A', to: 'B', folded: [], same: [], saved,
  final: saved.at(-1) ?? null, open: 0, ...extra,
})

describe('splitSigns', () => {
  it('stacks a negative step below zero, never netted against the others', () => {
    expect(splitSigns([0, 0.5, -0.2, 0])).toEqual({ up: [0, 0.5, 0, 0], down: [0, 0, -0.2, 0] })
  })
})

describe('hoverText', () => {
  it('gives each step and the total, the top step first', () => {
    const steps = [step('pv', 'PV', [0, 1.2]), step('nornwatt', 'Nornwatt', [0, -0.3])]
    expect(hoverText(steps, [0, 0.9], 1)).toBe('<b>Total +0.90 €</b><br>Nornwatt −0.30 €<br>PV +1.20 €')
  })
})

describe('spanWords', () => {
  it('names the levels a step spans and those folded into it', () => {
    expect(spanWords(step('nornwatt', 'Nornwatt', [], { from: 'PV + battery', to: 'the real house with Nornwatt' })))
      .toBe('What the real house with Nornwatt saved over "PV + battery", summed from the start of the range.')
    expect(spanWords(step('nornwatt', 'Nornwatt', [], { from: 'X', to: 'Y', folded: ['N'] })))
      .toContain('Includes "N"')
    expect(spanWords(step('nornwatt', 'Nornwatt', [], { from: 'X', to: 'Y', folded: ['N', 'M'] })))
      .toBe('What "Y" saved over "X", summed from the start of the range. Includes "N" and "M", left out here '
        + 'because there is no PV surplus to charge from.')
  })
})

describe('startNote', () => {
  const base = { window_start: '2026-12-10T00:00:00Z', since: '2026-12-01T00:00:00Z', pending: [] } as unknown as Levels
  it('says nothing when every level has data for the whole window', () => {
    expect(startNote(base)).toBeNull()
  })
  it('says from when the figures start when that cuts the window', () => {
    expect(startNote({ ...base, since: '2026-12-12T10:00:00Z' })).toMatch(/^Every level has data from .* on/)
  })
  it('says a level is being recomputed instead of showing figures', () => {
    expect(startNote({ ...base, pending: ['PV only'] })).toMatch(/^PV only: being recomputed/)
    expect(startNote({ ...base, pending: ['A', 'B'] }))
      .toBe('A, B: being recomputed from the history; the figures follow once that is done.')
  })
  it('says when a level has no data yet', () => {
    expect(startNote({ ...base, since: null })).toBe('Not every level has data yet.')
  })
})

describe('the levels before anything is measured', () => {
  const base = { window_start: '2026-12-10T00:00:00Z', since: '2026-12-12T10:00:00Z', pending: [],
    t: ['2026-12-12T10:15:00Z'] } as unknown as Levels
  it('say since when they measure during their first day, without figures', () => {
    const d = { ...base, state: 'measuring' } as Levels
    expect(startNote(d)).toMatch(/^Measuring since /)
    expect(levelsShown(d)).toBe(false)
  })
  it('say nothing is measured without a slot in the range', () => {
    const d = { ...base, state: 'not_measured', t: [] } as unknown as Levels
    expect(startNote(d)).toBe('Not measured yet')
    expect(levelsShown(d)).toBe(false)
  })
  it('show their figures once measured', () => {
    expect(levelsShown({ ...base, state: 'measured' } as Levels)).toBe(true)
  })
})
