// The installation's regional settings (GET /api/regional) for the
// formatting layer (lib/regional): loaded when the app starts and again after
// the settings are saved.  Until they arrive the UI keeps its own conventions.
import type { RegionalValues } from '../lib/regional'
import { fetchRegional } from '../api'
import { setRegional } from '../lib/regional'

let loading: Promise<void> | null = null

/** The effective value of each setting in GET /api/regional's answer. */
export function regionalValues(answer: unknown): RegionalValues {
  const settings = (answer as { settings?: Record<string, { value?: string | null }> } | null)?.settings ?? {}
  return {
    time_zone: settings.time_zone?.value ?? null,
    distance_unit: settings.distance_unit?.value ?? null,
    temperature_unit: settings.temperature_unit?.value ?? null,
    language: settings.language?.value ?? null,
    country: settings.country?.value ?? null,
  }
}

/** Loads the settings (once; again with *force*). */
export function loadRegional(force = false): Promise<void> {
  if (loading && !force) return loading
  loading = (async () => {
    try {
      setRegional(regionalValues(await fetchRegional()))
    } catch {
      loading = null   // try again on the next call
    }
  })()
  return loading
}
