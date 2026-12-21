// The savings against a simulated uncontrolled house.  *profile*: the
// comparison profile to show (stores/savingsProfile `chosenProfile`), null
// for the default one.
import type { Levels } from '../lib/savings/levels'
import type { ProfilesResponse, SavingsProfile } from '../lib/savingsProfile'
import type { Ok, SavingsResponse, SavingsSlotsResponse, SavingsTimelineResponse } from './types'
import { profileQuery } from '../lib/savingsProfile'
import { call, json } from './client'

const of = (profile: number | null) => (profile != null ? `&${profileQuery(profile)}` : '')

/** Of the default profile: what `projected` (observe mode) is compared with. */
export const fetchSavings = (hours: number) => call<SavingsResponse>(`/api/savings?hours=${hours}`)
/** The last *days* local calendar days, today included. */
export const fetchSavingsDays = (days: number, profile: number | null) =>
  call<SavingsResponse>(`/api/savings?days=${days}${of(profile)}`)
/** The savings timeline (server: _savings_timeline); *groups*: ids, or all. */
export const fetchSavingsTimeline = (days: number, groups: string[] | null, profile: number | null) =>
  call<SavingsTimelineResponse>(
    `/api/savings/timeline?days=${days}${groups ? `&groups=${encodeURIComponent(groups.join(','))}` : ''}${of(profile)}`)
/** Savings slots since `start`, with their totals. */
export const fetchSavingsSince = (start: Date, profile: number | null) =>
  call<SavingsSlotsResponse>(`/api/savings/slots?start=${encodeURIComponent(start.toISOString())}${of(profile)}`)
/** What each built-in level brought (independent of the profile shown). */
export const fetchSavingsLevels = (days: number) => call<Levels>(`/api/savings/levels?days=${days}`)

// The comparison profiles; creating one, deleting one (a user profile).
export const fetchSavingsProfiles = () => call<ProfilesResponse>('/api/savings/profiles')
export const createSavingsProfile = (body: { name: string, entity_id: string, settings: Record<string, unknown> }) =>
  call<SavingsProfile>('/api/savings/profiles', json('POST', body))
export const deleteSavingsProfile = (id: number) => call<Ok>(`/api/savings/profiles/${id}`, { method: 'DELETE' })
