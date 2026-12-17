import type { ProfilesResponse } from './savingsProfile'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const LIST: ProfilesResponse = {
  default: 1,
  max_user_profiles: 5,
  profiles: [
    { id: 1, name: 'Without Nornwatt', kind: 'user', key: null, entity_id: 'savings', entities: [],
      created_at: '2026-01-01T00:00:00Z', since: '2026-01-01T00:00:00Z', pending: false, devices: [], settings: {} },
    { id: 2, name: 'PV only', kind: 'builtin', key: 'pv_only', entity_id: 'savings_pv_only', entities: [],
      created_at: '2026-12-01T00:00:00Z', since: '2026-12-02T10:15:00Z', pending: false, devices: [], settings: {} },
  ],
  devices: [],
  charger_behaviours: [],
}

async function fresh() {
  vi.resetModules()
  return await import('./savingsProfile')
}

describe('the comparison profile shown', () => {
  beforeEach(() => localStorage.clear())

  it('is the default one until one is chosen, and kept in the browser', async () => {
    const m = await fresh()
    expect(m.chosenProfile.value).toBeNull()
    expect(m.profileQuery()).toBe('')
    expect(m.shownProfile(LIST, null)?.id).toBe(1)
    m.chooseProfile(2)
    expect(m.profileQuery()).toBe('profile=2')
    const again = await fresh()
    expect(again.chosenProfile.value).toBe(2)
    again.chooseProfile(null)
    expect(localStorage.getItem('nornwatt.savingsProfile')).toBeNull()
  })

  it('falls back to the default when the chosen one is gone', async () => {
    const m = await fresh()
    expect(m.shownProfile(LIST, 9)?.id).toBe(1)
    expect(m.shownProfile(null, 2)).toBeNull()
  })

  it('ignores a stored value that is no profile id', async () => {
    localStorage.setItem('nornwatt.savingsProfile', 'abc')
    expect((await fresh()).chosenProfile.value).toBeNull()
  })

  it('has data from the day of its first slot on, none before', async () => {
    const m = await fresh()
    const since = new Date(LIST.profiles[1].since!)
    const dayBefore = new Date(since)
    dayBefore.setDate(dayBefore.getDate() - 1)
    expect(m.hasDataOn(LIST.profiles[1], since)).toBe(true)
    expect(m.hasDataOn(LIST.profiles[1], dayBefore)).toBe(false)
    expect(m.hasDataOn({ ...LIST.profiles[1], since: null }, since)).toBe(false)
  })
})
