import type { SavingsResponse } from '../api'
import { ref, computed, watch } from 'vue'
import { fetchSavingsDays, readableError } from '../api'
import { chosenProfile } from '../stores/savingsProfile'
import { SAVINGS_RANGES as RANGES } from '../lib/savingsRange'
import { savingsRange } from '../stores/savingsRange'

// The saved figures against a simulated uncontrolled house (see
// core/savings/): today, the last 3 and 7 days in total and per group, and
// the same for the range chosen (lib/savingsRange, shared by every view)
// (the batteries together, each car, each controlled device), the groups
// themselves and the totals (battery wear).  Used by the Savings page and by
// the "What it saved" section of a device page; the chart is SavingsTimeline.

export function useSavings() {
  const range = savingsRange   // one range for every savings view
  const data = ref<SavingsResponse | null>(null)
  const loaded = ref(false)
  const error = ref<string | null>(null)
  let request = 0
  async function load() {
    const mine = ++request
    try {
      const resp = await fetchSavingsDays(range.value.days, chosenProfile.value)
      if (mine !== request) return  // a newer call won
      data.value = resp
      error.value = null
    } catch (e) {
      if (mine === request) error.value = readableError(e)
    }
    if (mine === request) loaded.value = true
  }

  // Another comparison profile or range chosen: its figures.
  watch([chosenProfile, range], () => { if (loaded.value) load() })

  const totals = computed(() => data.value?.totals ?? null)
  // The saved figure of today, the last 3 and the last 7 days.
  const figures = computed(() => data.value?.figures ?? [])
  // The same figure for the chosen range (per group in `by_group`), or null.
  const window = computed(() => data.value?.window ?? null)
  // Slots recomputed after the baseline changed ({from, to, at, …}), or null.
  const recomputed = computed(() => data.value?.recomputed ?? null)
  const groups = computed(() => data.value?.groups ?? [])
  // The profile the figures are of, and its first recorded slot.
  const profile = computed(() => data.value?.profile ?? null)
  const since = computed(() => data.value?.since ?? null)

  return { RANGES, range, loaded, error, load, totals, figures, recomputed, groups, profile, since, window, data }
}

export { RANGES }
