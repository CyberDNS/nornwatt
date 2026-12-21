// The comparison profiles the savings figures are shown against (server:
// core/savings_profiles).  Every profile is recorded all the time; which one
// the pages show is only a view (stores/savingsProfile).
import type { ParamSpec } from '../api'

export interface ProfileDevice {
  device_id: string
  kind: 'pv' | 'battery' | 'charger' | 'device'
  label: string
  setting: string
  start?: string | null
  end?: string | null
  level?: number | null
  /** The option's values as the profile editor's form holds them. */
  options?: Record<string, unknown>
  added?: boolean
  text?: string
}

/** A field of a device's options, in the config UI's spec form (server:
 *  ``core/savings_profiles.options_json``); the first one is the choice. */
export type OptionSpec = ParamSpec

/** A device a new user profile can choose an option for. */
export interface ProfileOptionDevice {
  device_id: string
  kind: ProfileDevice['kind']
  label: string
  fields: Record<string, OptionSpec>
  default: Record<string, unknown>
  /** Choices that need PV, not offered while the profile leaves it out. */
  needs_pv?: { choices: string[], reason: string }
}

export interface SavingsProfile {
  id: number
  name: string
  kind: 'builtin' | 'user'
  key: string | null
  entity_id: string
  entities: { name: string, unique_id: string, entity_id: string | null }[]
  created_at: string
  since: string | null
  pending: boolean
  devices: ProfileDevice[]
  settings: Record<string, unknown>
}

export interface ProfilesResponse {
  default: number
  max_user_profiles: number
  profiles: SavingsProfile[]
  devices: ProfileOptionDevice[]
}

/** The profile to show: the chosen one while it exists, else the default. */
export function shownProfile(list: ProfilesResponse | null, chosen: number | null): SavingsProfile | null {
  if (!list) return null
  return list.profiles.find(p => p.id === chosen)
    ?? list.profiles.find(p => p.id === list.default)
    ?? list.profiles[0]
    ?? null
}

/** `profile=<id>` for the savings API, '' for the default. */
export function profileQuery(chosen: number | null): string {
  return chosen != null ? `profile=${chosen}` : ''
}

/** Days before *since* have no data for the profile. */
export function hasDataOn(profile: SavingsProfile | null, day: Date): boolean {
  if (!profile?.since) return false
  const since = new Date(profile.since)
  const end = new Date(day)
  end.setHours(24, 0, 0, 0)
  return end > since
}
