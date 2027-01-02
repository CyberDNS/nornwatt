// Today in the house, for the Home page: the energy since midnight and its
// grid energy per tariff, today's cost, the saved figure of today and the
// last 3 and 7 days (as on the Savings page).
import type { TariffUse } from '../api'
import { computed, ref, watch } from 'vue'
import { fetchEnergy, fetchSavingsDays, fetchSavingsSince } from '../api'
import { t } from '../i18n'
import { startOfToday } from '../lib/plotTime'
import type { FigureState } from '../lib/savings'
import { chosenProfile } from '../stores/savingsProfile'
import { usePolling } from './usePolling'

/** The saved figure of a window of local days, today included (in the currency),
 *  with whether anything is measured behind it and since when. */
export interface SavingWindow { days: number, saving: number | null, state?: FigureState, since?: string | null }

/** The windows "Saved by planning" shows: today, 3 and 7 days. */
export const SAVING_WINDOWS = [1, 3, 7] as const

/** The windows from the server's figures (``/api/savings`` ``figures``,
 *  each with its ``days`` and ``saved``): the same numbers as the Savings
 *  page.  A window without a figure has ``null``. */
export function savingWindows(
  figures: { days: number, saved: number | null, state?: FigureState, since?: string | null }[],
  windows: readonly number[] = SAVING_WINDOWS,
): SavingWindow[] {
  return windows.map((days) => {
    const f = figures.find(x => x.days === days)
    return { days, saving: f?.saved ?? null, state: f?.state, since: f?.since }
  })
}

/** How a tariff's row is named: "<label> tariff", and under it "for
 *  <devices>" only when the devices are not already its name (case, spaces
 *  and hyphens aside): a "Heatpump" tariff for "Heat Pump" says it once. */
export function tariffRow(tariff: { label: string, devices: string[] }): { title: string, sub: string | null } {
  const norm = (v: string) => v.toLowerCase().replace(/[\s\-_]+/g, '')
  const label = norm(tariff.label)
  const sub = tariff.devices.length && !(tariff.devices.length === 1 && norm(tariff.devices[0]) === label)
    ? t('savings.today.tariffFor', { devices: tariff.devices.join(', ') })
    : null
  return { title: t('savings.today.tariffTitle', { label: tariff.label }), sub }
}

export function useToday() {
  const energy = ref<{ solar: number, imported: number, exported: number, used: number } | null>(null)
  const tariffs = ref<TariffUse[]>([])
  /** Today's cost so far (in the currency). */
  const cost = ref<number | null>(null)
  /** The saved figure of today, the last 3 and the last 7 days. */
  const savings = ref<SavingWindow[]>([])
  /** The money held for later  now (in the currency): paid by one house before the other,
   *  not in the saved figures; null before the first figures. */
  const open = ref<number | null>(null)
  /** Whether today's figure is measured: while not, its open money is no amount to show. */
  const openMeasured = ref(false)
  const loaded = ref(false)

  async function loadMeasured() {
    // The server splits the measurements (/api/energy): it knows the meters.
    const resp = await fetchEnergy(startOfToday())
    const totals = resp.totals
    energy.value = (resp.series ?? []).length
      ? { solar: totals.solar_kwh, imported: totals.import_kwh, exported: totals.export_kwh, used: totals.used_kwh }
      : null
    tariffs.value = resp.tariffs ?? []
  }

  async function loadSavings() {
    const [today, week] = await Promise.allSettled([fetchSavingsSince(startOfToday(), chosenProfile.value), fetchSavingsDays(7, chosenProfile.value)])
    cost.value = today.status === 'fulfilled' ? today.value?.totals?.real_cost ?? null : null
    savings.value = week.status === 'fulfilled' && week.value?.figures?.length
      ? savingWindows(week.value.figures)
      : []
    const day = week.status === 'fulfilled' ? week.value?.figures?.find(f => f.days === 1) : undefined
    open.value = day?.open ?? null
    openMeasured.value = day != null && day.state !== 'not_measured' && day.state !== 'measuring'
  }

  async function refresh() {
    await Promise.allSettled([loadMeasured(), loadSavings()])
    loaded.value = true
  }

  usePolling(refresh, 5 * 60_000)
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

  return { energy, tariffs, cost, savings, open, openMeasured, selfSufficiency, loaded, refresh }
}
