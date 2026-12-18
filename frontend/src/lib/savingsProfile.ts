// The comparison profile the savings figures are shown against (server:
// core/savings_profiles).  Every profile is recorded all the time; which one
// the pages show is only a view, kept in this browser.  Home, the Savings page
// and the device pages all show the same one.
import { computed, ref } from 'vue'
import { fetchSavingsProfiles } from '../api.js'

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
export type OptionSpec = Record<string, any> & {
  label?: string
  choices?: string[]
  choice_labels?: Record<string, string>
  choice_help?: Record<string, string>
  default?: unknown
  when?: Record<string, unknown>
}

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

const KEY = 'nornwatt.savingsProfile'

function stored(): number | null {
  try {
    const v = Number(localStorage.getItem(KEY))
    return Number.isInteger(v) && v > 0 ? v : null
  } catch {
    return null
  }
}

/** The profile chosen in this browser (null: the default one). */
export const chosenProfile = ref<number | null>(stored())

export function chooseProfile(id: number | null): void {
  chosenProfile.value = id
  try {
    if (id == null) localStorage.removeItem(KEY)
    else localStorage.setItem(KEY, String(id))
  } catch { /* private mode: for this page only */ }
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
export function profileQuery(chosen: number | null = chosenProfile.value): string {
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

// The list, loaded once and shared; reload() after a change.
const list = ref<ProfilesResponse | null>(null)
let loading: Promise<void> | null = null

async function fetchList(): Promise<void> {
  list.value = await fetchSavingsProfiles()
  // A chosen profile that is gone (deleted elsewhere): back to the default.
  if (chosenProfile.value != null && !list.value?.profiles.some(p => p.id === chosenProfile.value)) {
    chooseProfile(null)
  }
}

export function useSavingsProfiles() {
  if (!list.value && !loading) loading = fetchList().catch(() => {}).finally(() => { loading = null })
  const shown = computed(() => shownProfile(list.value, chosenProfile.value))
  async function reload() {
    loading = fetchList().finally(() => { loading = null })
    await loading
  }
  return { list, shown, chosen: chosenProfile, choose: chooseProfile, reload }
}
