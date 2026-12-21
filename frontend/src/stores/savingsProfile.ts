// The comparison profile chosen in this browser and the list of profiles:
// Home, the Savings page and the device pages all show the same one
// (lib/savingsProfile has the types and what is shown for a choice).
import type { ProfilesResponse } from '../lib/savingsProfile'
import { computed, ref } from 'vue'
import { fetchSavingsProfiles } from '../api'
import { shownProfile } from '../lib/savingsProfile'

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
