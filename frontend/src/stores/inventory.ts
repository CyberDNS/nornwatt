// What the house has, for parts of the shell that depend on it (navigation,
// status bar, device lists).  One shared copy, refreshed with every new plan.
import { ref, watch } from 'vue'
import type { Charger, Vehicle } from '../api'
import { fetchChargers, fetchVehicles } from '../api'
import { t } from '../i18n'
import { planVersion } from './status'

export const vehicles = ref<Vehicle[]>([])
export const chargers = ref<Charger[]>([])
/** False until the first answer, so the shell does not flash "no cars". */
export const inventoryLoaded = ref(false)

let started = false

export async function refreshInventory(): Promise<void> {
  try {
    const [list, chs] = await Promise.all([fetchVehicles(), fetchChargers().catch(() => [])])
    vehicles.value = Array.isArray(list) ? list : []
    chargers.value = Array.isArray(chs) ? chs : []
    inventoryLoaded.value = true
  } catch {
    /* keep what we have; the status banner reports an unreachable server */
  }
}

export function startInventory(): void {
  if (started) return
  started = true
  refreshInventory()
  watch(planVersion, refreshInventory)
  setInterval(refreshInventory, 5 * 60_000)
}

/** The charger a car charges at: where it is plugged in, else the one it is the default car of. */
export function chargerOf(vehicleId: string): Charger | null {
  const car = vehicles.value.find(v => v.vehicle_id === vehicleId)
  return chargers.value.find(c => c.charger_id === car?.charger_id)
    ?? chargers.value.find(c => c.default_vehicle === vehicleId)
    ?? null
}

/** Who is at a charger right now, in words. */
export function chargerOccupant(chargerId: string): string {
  const c = chargers.value.find(x => x.charger_id === chargerId)
  if (!c) return ''
  if (!c.plugged) return t('shell.charger.empty')
  if (c.session?.guest) return t('shell.charger.guest')
  const car = vehicles.value.find(v => v.vehicle_id === c.session?.vehicle_id)
  return car ? t('shell.charger.car', { car: car.label }) : t('shell.charger.unknownCar')
}
