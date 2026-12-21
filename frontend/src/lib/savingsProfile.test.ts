import type { ProfilesResponse } from './savingsProfile'
import { describe, expect, it } from 'vitest'
import { hasDataOn, profileQuery, shownProfile } from './savingsProfile'

const LIST: ProfilesResponse = {
  default: 1,
  max_user_profiles: 5,
  profiles: [
    { id: 1, name: 'Without Nornwatt', kind: 'user', key: null, entity_id: 'savings', entities: [],
      created_at: '2026-01-01T00:00:00Z', since: '2026-01-01T00:00:00Z', pending: false, devices: [], settings: {} },
    { id: 2, name: 'PV only, cars charge at plug-in', kind: 'builtin', key: 'pv_only', entity_id: 'savings_pv_only', entities: [],
      created_at: '2026-12-01T00:00:00Z', since: '2026-12-02T10:15:00Z', pending: false, devices: [], settings: {} },
  ],
  devices: [],
}

describe('the comparison profile shown', () => {
  it('is the default one until one is chosen', () => {
    expect(profileQuery(null)).toBe('')
    expect(profileQuery(2)).toBe('profile=2')
    expect(shownProfile(LIST, null)?.id).toBe(1)
    expect(shownProfile(LIST, 2)?.id).toBe(2)
  })

  it('falls back to the default when the chosen one is gone', () => {
    expect(shownProfile(LIST, 9)?.id).toBe(1)
    expect(shownProfile(null, 2)).toBeNull()
  })

  it('has data from the day of its first slot on, none before', () => {
    const since = new Date(LIST.profiles[1].since!)
    const dayBefore = new Date(since)
    dayBefore.setDate(dayBefore.getDate() - 1)
    expect(hasDataOn(LIST.profiles[1], since)).toBe(true)
    expect(hasDataOn(LIST.profiles[1], dayBefore)).toBe(false)
    expect(hasDataOn({ ...LIST.profiles[1], since: null }, since)).toBe(false)
  })
})
