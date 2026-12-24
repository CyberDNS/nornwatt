// What Nornwatt does with a device of the Energy dashboard, in the two lists
// of `energy_dashboard:` (exclude, heating_cooling).  An entry may be named
// there by its sensors, its name or its id: every form is found and replaced
// by its energy sensor, which stays the same when the device is renamed.
import type { DashboardEntry } from '../api'

export type DashboardUse = 'appliance' | 'heating_cooling' | 'left_out'
type Values = Record<string, unknown>
type Entry = Pick<DashboardEntry, 'stat' | 'keys'>

const list = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : [])
const names = (e: Entry, v: unknown) => list(v).some(x => e.keys.includes(x.toLowerCase()))

export function useOf(e: Entry, values: Values): DashboardUse {
  return names(e, values.exclude) ? 'left_out' : names(e, values.heating_cooling) ? 'heating_cooling' : 'appliance'
}

export function setUse(e: Entry, use: DashboardUse, values: Values): Values {
  const without = (v: unknown) => list(v).filter(x => !e.keys.includes(x.toLowerCase()))
  const lists: Record<string, string[]> = { exclude: without(values.exclude), heating_cooling: without(values.heating_cooling) }
  if (use === 'left_out') lists.exclude.push(e.stat)
  if (use === 'heating_cooling') lists.heating_cooling.push(e.stat)
  const out: Values = { ...values }
  for (const [k, v] of Object.entries(lists)) {
    if (v.length) out[k] = v
    else delete out[k]
  }
  return out
}
