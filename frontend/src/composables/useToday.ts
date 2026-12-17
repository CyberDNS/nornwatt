// Today in the house, for the Home page: the energy since midnight and its
// grid energy per tariff, today's cost, the saved figure of today and the
// last 3 and 7 days (as on the Savings page), and the controllable devices with their plan (what changes next).
import type { Ref } from 'vue'
import type { Status } from './usePowerFlow'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchControllable, fetchEnergy, fetchSavingsDays, fetchSavingsSince } from '../api.js'
import { startOfToday } from '../lib/plotTime'
import { chosenProfile } from '../lib/savingsProfile'
import { planVersion } from './useStatus.js'

/* eslint-disable @typescript-eslint/no-explicit-any */

/** Grid energy on one tariff today. */
export interface TariffUse {
  tariff_id: string
  label: string
  default: boolean
  /** Loads billed on this tariff apart from the house. */
  devices: string[]
  import_kwh: number
  cost_eur: number | null
}

/** The saved figure of a window of local days, today included (€). */
export interface SavingWindow { days: number, saving: number | null }

/** The windows "Saved by planning" shows: today, 3 and 7 days. */
export const SAVING_WINDOWS = [1, 3, 7] as const

/** The windows from the server's figures (``/api/savings`` ``figures``,
 *  each with its ``days`` and ``saved``): the same numbers as the Savings
 *  page.  A window without a figure has ``null``. */
export function savingWindows(
  figures: { days: number, saved: number }[], windows: readonly number[] = SAVING_WINDOWS,
): SavingWindow[] {
  return windows.map(days => ({ days, saving: figures.find(f => f.days === days)?.saved ?? null }))
}

/** How a tariff's row is named: "<label> tariff", and under it "for
 *  <devices>" only when the devices are not already its name (case, spaces
 *  and hyphens aside): a "Heatpump" tariff for "Heat Pump" says it once. */
export function tariffRow(t: { label: string, devices: string[] }): { title: string, sub: string | null } {
  const norm = (v: string) => v.toLowerCase().replace(/[\s\-_]+/g, '')
  const label = norm(t.label)
  const sub = t.devices.length && !(t.devices.length === 1 && norm(t.devices[0]) === label)
    ? `for ${t.devices.join(', ')}`
    : null
  return { title: `${t.label} tariff`, sub }
}

export function useToday(_status: Ref<Status | null>) {
  const energy = ref<{ solar: number, imported: number, exported: number, used: number } | null>(null)
  const tariffs = ref<TariffUse[]>([])
  /** Today's cost so far (€). */
  const cost = ref<number | null>(null)
  /** The saved figure of today, the last 3 and the last 7 days. */
  const savings = ref<SavingWindow[]>([])
  /** The money held for later now (€): paid by one house before the other,
   *  not in the saved figures; null before the first figures. */
  const open = ref<number | null>(null)
  const controllable = ref<any[]>([])
  const loaded = ref(false)
  let timer: ReturnType<typeof setInterval> | undefined

  async function loadMeasured() {
    // The server splits the measurements (/api/energy): it knows the meters.
    const resp = await fetchEnergy(startOfToday())
    const t = resp.totals
    energy.value = (resp.series ?? []).length
      ? { solar: t.solar_kwh, imported: t.import_kwh, exported: t.export_kwh, used: t.used_kwh }
      : null
    tariffs.value = resp.tariffs ?? []
  }

  async function loadControllable() {
    controllable.value = (await fetchControllable().catch(() => null))?.devices ?? []
  }

  async function loadSavings() {
    const [today, week] = await Promise.allSettled([fetchSavingsSince(startOfToday()), fetchSavingsDays(7)])
    cost.value = today.status === 'fulfilled' ? today.value?.totals?.real_cost ?? null : null
    savings.value = week.status === 'fulfilled' && week.value?.figures?.length
      ? savingWindows(week.value.figures)
      : []
    open.value = week.status === 'fulfilled'
      ? week.value?.figures?.find((f: { days: number }) => f.days === 1)?.open ?? null
      : null
  }

  async function refresh() {
    await Promise.allSettled([loadMeasured(), loadControllable(), loadSavings()])
    loaded.value = true
  }

  onMounted(() => { refresh(); timer = setInterval(refresh, 5 * 60_000) })
  onUnmounted(() => clearInterval(timer))
  watch(planVersion, () => { loadControllable() })
  watch(chosenProfile, () => { loadSavings() })

  /** Share of the energy the house took in today that was its own solar
   *  production: what it produced and kept, against that plus the import.
   *  Batteries do not distort it: charging them from the grid is import,
   *  charging them from solar is production that was kept. */
  const selfSufficiency = computed(() => {
    const e = energy.value
    if (!e) return null
    const own = Math.max(e.solar - e.exported, 0)
    return own + e.imported > 0.05 ? own / (own + e.imported) : null
  })

  return { energy, tariffs, cost, savings, open, selfSufficiency, controllable, loaded, refresh }
}
