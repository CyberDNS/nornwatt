// Today in the house, for the Home page: the energy since midnight and its
// grid energy per tariff, today's cost, the saving of the last 3, 7 and 30
// days, and the controllable devices with their plan (what changes next).
import type { Ref } from 'vue'
import type { Status } from './usePowerFlow'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchControllable, fetchEnergy, fetchSavings, fetchSavingsSince } from '../api.js'
import { startOfToday } from '../lib/plotTime'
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

/** The realized saving over the last days (€): today and the days before it. */
export interface SavingWindow { days: number, saving: number | null }

/** The windows "Saved by planning" shows. */
export const SAVING_WINDOWS = [3, 7, 30] as const

/** The realized saving of each window of *days* local days, today included,
 *  from day buckets (``/api/savings`` ``buckets``, each with its ``start``
 *  and ``real``).  A window that reaches before the first bucket counts
 *  what there is; ``null`` when no bucket falls in it. */
export function savingWindows(
  buckets: { start: string, real: number }[], today: Date, windows: readonly number[] = SAVING_WINDOWS,
): SavingWindow[] {
  return windows.map((days) => {
    const from = new Date(today.getFullYear(), today.getMonth(), today.getDate() - (days - 1)).getTime()
    const mine = buckets.filter(b => new Date(b.start).getTime() >= from)
    return { days, saving: mine.length ? mine.reduce((a, b) => a + (b.real ?? 0), 0) : null }
  })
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
  /** The realized saving over the last 3, 7 and 30 days. */
  const savings = ref<SavingWindow[]>([])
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
    const [today, month] = await Promise.allSettled([fetchSavingsSince(startOfToday()), fetchSavings(30 * 24)])
    cost.value = today.status === 'fulfilled' ? today.value?.totals?.real_cost ?? null : null
    savings.value = month.status === 'fulfilled' && month.value?.bucket === 'day'
      ? savingWindows(month.value.buckets ?? [], new Date())
      : []
  }

  async function refresh() {
    await Promise.allSettled([loadMeasured(), loadControllable(), loadSavings()])
    loaded.value = true
  }

  onMounted(() => { refresh(); timer = setInterval(refresh, 5 * 60_000) })
  onUnmounted(() => clearInterval(timer))
  watch(planVersion, () => { loadControllable() })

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

  return { energy, tariffs, cost, savings, selfSufficiency, controllable, loaded, refresh }
}
