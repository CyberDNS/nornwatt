// Today in the house: what was measured since midnight, and what the plan and
// the forecasts say for the rest of the day.  For the Home page.
import type { Ref } from 'vue'
import type { Status } from './usePowerFlow'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchControllable, fetchEnergy, fetchForecast, fetchPlan, fetchSavingsSince } from '../api.js'
import { startOfToday } from '../lib/plotTime'
import { planVersion } from './useStatus.js'

/* eslint-disable @typescript-eslint/no-explicit-any */

/** Power at one time: solar, the consumption by what it is for, the batteries. */
export interface TodayPoint {
  t: string
  solarKw: number
  /** Everything without a meter of its own, and the appliances. */
  homeKw: number
  heatingKw: number
  carsKw: number
  socPct: number | null
}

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

/** Import prices of one tariff over the plan's horizon. */
export interface TariffPrices {
  tariff_id: string
  label: string
  default: boolean
  devices: string[]
  /** The same price at every time: a figure, not a curve. */
  fixed: boolean
  points: { t: string, price: number, estimated: boolean }[]
}

export function useToday(status: Ref<Status | null>) {
  const measured = ref<TodayPoint[]>([])
  const planned = ref<TodayPoint[]>([])
  const tariffPrices = ref<TariffPrices[]>([])
  const energy = ref<{ solar: number, imported: number, exported: number, used: number } | null>(null)
  const tariffs = ref<TariffUse[]>([])
  /** `booked`: realized so far today; `planned`: what the plan expects of the rest of today (null: no plan);
   *  `saving`: both (see the Savings page). */
  const savings = ref<{ saving: number, booked: number, planned: number | null, cost: number } | null>(null)
  const controllable = ref<any[]>([])
  const loaded = ref(false)
  let timer: ReturnType<typeof setInterval> | undefined

  async function loadMeasured() {
    // The server splits the measurements (/api/energy): it knows the meters.
    const resp = await fetchEnergy(startOfToday())
    measured.value = (resp.series ?? []).map((b: any): TodayPoint => ({
      t: b.t, solarKw: b.solar_kw, socPct: b.soc_pct,
      homeKw: b.purposes_kw.household ?? 0,
      heatingKw: b.purposes_kw.heating_cooling ?? 0,
      carsKw: b.purposes_kw.mobility ?? 0,
    }))
    const t = resp.totals
    energy.value = measured.value.length
      ? { solar: t.solar_kwh, imported: t.import_kwh, exported: t.export_kwh, used: t.used_kwh }
      : null
    tariffs.value = resp.tariffs ?? []
  }

  async function loadPlanned() {
    const [plan, forecast, ctrl] = await Promise.all([fetchPlan(), fetchForecast(), fetchControllable().catch(() => null)])
    controllable.value = ctrl?.devices ?? []
    const end = startOfToday().getTime() + 24 * 3600_000
    // Stored energy over all batteries per plan step, as a share of their capacity.
    const caps: Record<string, { capacity_kwh?: number }> = forecast.storage_capacity ?? {}
    const capacity = Object.values(caps).reduce((a, c) => a + (c.capacity_kwh ?? 0), 0)
    const stored = new Map<string, number>()
    // What the plan lets the cars and the controlled heating and cooling draw.
    const devices = new Map((status.value?.devices ?? []).map(d => [d.device_id, d]))
    const cars = new Map<string, number>()
    const heatingPlanned = new Map<string, number>()
    for (const i of plan.intents ?? []) {
      if (i.stored_energy_kwh != null && caps[i.device_id]?.capacity_kwh) {
        stored.set(i.timestep, (stored.get(i.timestep) ?? 0) + i.stored_energy_kwh)
      }
      const d = devices.get(i.device_id)
      const kw = Math.max(i.planned_kw ?? 0, 0)
      if (!d || !kw) continue
      if (d.category === 'charger') cars.set(i.timestep, (cars.get(i.timestep) ?? 0) + kw)
      else if (d.category === 'thermal_load') heatingPlanned.set(i.timestep, (heatingPlanned.get(i.timestep) ?? 0) + kw)
    }
    const solved = new Map<string, number>((plan.flows ?? []).map((f: any) => [f.timestep, f.pv_kw]))
    const ts: string[] = forecast.timestamps ?? []
    // The forecast per consumer says which part of the consumption heats and cools.
    const heatingForecast: number[][] = (forecast.consumption_by_device ?? [])
      .filter((d: any) => d.purpose === 'heating_cooling').map((d: any) => d.kw)
    planned.value = ts
      .map((t, i): TodayPoint => {
        const total = forecast.consumption_kw[i] ?? 0
        const heating = Math.min(heatingForecast.reduce((a, kw) => a + (kw[i] ?? 0), 0), total)
        return {
          t, solarKw: solved.get(t) ?? forecast.pv_kw[i] ?? 0,
          homeKw: total - heating,
          heatingKw: heating + (heatingPlanned.get(t) ?? 0),
          carsKw: cars.get(t) ?? 0,
          socPct: capacity && stored.has(t) ? stored.get(t)! / capacity * 100 : null,
        }
      })
      .filter(p => new Date(p.t).getTime() < end)
    const variable: number[] = forecast.variable_prices?.length ? forecast.variable_prices : (forecast.prices ?? [])
    const estimated: boolean[] = forecast.variable_price_is_estimated ?? []
    const main = ts.map((t, i) => ({ t, price: variable[i], estimated: !!estimated[i] })).filter(p => p.price != null)
    const flat = (points: { price: number }[]) =>
      points.length > 0 && Math.max(...points.map(p => p.price)) - Math.min(...points.map(p => p.price)) < 1e-6
    tariffPrices.value = [
      {
        tariff_id: forecast.default_tariff?.tariff_id ?? 'default', label: forecast.default_tariff?.label ?? 'Import price',
        default: true, devices: [], fixed: flat(main), points: main,
      },
      ...(forecast.tariff_prices ?? []).map((tp: any): TariffPrices => ({
        tariff_id: tp.tariff_id, label: tp.label, default: false, devices: tp.devices ?? [], fixed: !!tp.fixed,
        points: ts.map((t, i) => ({ t, price: tp.prices[i], estimated: false })).filter(p => p.price != null),
      })),
    ].filter(tp => tp.points.length)
  }

  async function loadSavings() {
    try {
      const resp = await fetchSavingsSince(startOfToday())
      const t = resp.totals
      const today = (resp.days ?? []).find((d: any) => d.realized != null && d.planned != null)
      const planned: number | null = today?.planned ?? null
      savings.value = t
        ? { saving: (t.real ?? 0) + (planned ?? 0), booked: t.real ?? 0, planned, cost: t.real_cost ?? 0 }
        : null
    } catch {
      savings.value = null
    }
  }

  async function refresh() {
    await Promise.allSettled([loadMeasured(), loadPlanned(), loadSavings()])
    loaded.value = true
  }

  onMounted(() => { refresh(); timer = setInterval(refresh, 5 * 60_000) })
  onUnmounted(() => clearInterval(timer))
  watch(planVersion, () => { loadPlanned() })
  // The first status tells which devices exist.
  const stop = watch(status, (s) => { if (s) { stop(); loadPlanned() } })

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

  return { measured, planned, tariffPrices, energy, tariffs, savings, selfSufficiency, controllable, loaded, refresh }
}
