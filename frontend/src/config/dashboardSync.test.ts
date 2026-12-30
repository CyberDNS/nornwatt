import { describe, expect, it } from 'vitest'
import { stateText, syncSentence } from './dashboardSync'

const ok = { ok: true as const, errors: [], reachable: true, enabled: true, applied: false }
const labelOf = (id: string | null) => (id === 'wallbox' ? 'Wallbox' : id ?? '')

describe('the devices of the Energy dashboard', () => {
  it('says what fetching the dashboard came to in one sentence', () => {
    expect(syncSentence({ ...ok, applied: true, new: ['Dryer'], measured: ['Fridge'], gone: ['Old lamp'],
      not_used: [{ name: 'Charger', reason: 'own', device_id: 'wallbox' }] }, labelOf))
      .toBe('New: Dryer; measured now instead of estimated: Fridge; gone: Old lamp; '
        + 'not taken over: Charger (already set up as Wallbox).')
    expect(syncSentence({ ...ok, new: [], gone: [] }, labelOf)).toBe('Everything is up to date.')
    expect(syncSentence({ ...ok, not_used: [{ name: 'Fan', reason: 'no_learning', device_id: null }] }, labelOf))
      .toBe('Everything is up to date; not taken over: Fan (only an energy meter, and learning is off).')
  })

  it('says when Home Assistant cannot be reached or answers empty', () => {
    expect(syncSentence({ ok: true, errors: [], reachable: false, enabled: true }, labelOf))
      .toBe('Home Assistant cannot be reached right now, so nothing changed.')
    expect(syncSentence({ ...ok, empty: true }, labelOf)).toMatch(/^Home Assistant answers without any devices right now\. Nothing was removed/)
    expect(syncSentence({ ok: false, errors: ['boom'] }, labelOf)).toBe('The Energy dashboard could not be fetched: boom.')
  })

  it('names what runs of each device, and what helps an estimated one', () => {
    expect(stateText({ state: 'measured' })).toBe('Measured by its power sensor')
    expect(stateText({ state: 'estimated' })).toMatch(/^Estimated from its energy meter\. Add its power sensor/)
    expect(stateText({ state: 'learning' })).toMatch(/^Still learning/)
    expect(stateText({ state: 'pending' })).toMatch(/^Not running yet/)
    expect(stateText({ state: 'own' })).toBe('')
    expect(stateText({ state: 'left_out' })).toBe('')
  })
})
