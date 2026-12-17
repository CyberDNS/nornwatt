import { ref, computed, watch } from 'vue'
import { fetchSavingsDays } from '../api.js'
import { chosenProfile } from '../lib/savingsProfile'

// The saved figures against a simulated uncontrolled house (see
// core/savings.py): today, the last 3 and 7 days in total and per group
// (the batteries together, each car, each controlled device), the groups
// themselves and the totals (battery wear).  Used by the Savings page and by
// the "What it saved" section of a device page; the chart is SavingsTimeline.

const RANGES = [
  { days: 1, label: 'Today' },
  { days: 3, label: '3 d' },
  { days: 7, label: '7 d' },
  { days: 30, label: '30 d' },
  { days: 90, label: '90 d' },
  { days: 365, label: '1 y' },
]

export function useSavings(initial = RANGES[2]) {
  const range = ref(initial)
  const data = ref(null)
  const loaded = ref(false)
  const error = ref(null)
  let request = 0
  async function load(r = range.value) {
    const mine = ++request
    try {
      const resp = await fetchSavingsDays(r.days)
      if (mine !== request) return  // a newer call won
      data.value = resp
      range.value = r
      error.value = null
    } catch (e) {
      if (mine === request) error.value = String(e.message ?? e)
    }
    if (mine === request) loaded.value = true
  }

  // Another comparison profile chosen: its figures.
  watch(chosenProfile, () => { if (loaded.value) load() })

  const totals = computed(() => data.value?.totals ?? null)
  // The saved figure of today, the last 3 and the last 7 days.
  const figures = computed(() => data.value?.figures ?? [])
  // Slots recomputed after the baseline changed ({from, to, at, …}), or null.
  const recomputed = computed(() => data.value?.recomputed ?? null)
  const groups = computed(() => data.value?.groups ?? [])
  // The profile the figures are of, and its first recorded slot.
  const profile = computed(() => data.value?.profile ?? null)
  const since = computed(() => data.value?.since ?? null)

  return { RANGES, range, loaded, error, load, totals, figures, recomputed, groups, profile, since, data }
}

export { RANGES }
