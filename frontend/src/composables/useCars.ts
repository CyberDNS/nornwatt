// Cars, chargers and the planned charging per car, kept fresh: every minute
// and the moment the server publishes a new plan.  The cars and chargers are
// the shared ones (stores/inventory), the plan the shared one (useControllable).
import type { ControllableDevice } from '../api'
import { ref } from 'vue'
import { chargers, refreshInventory, vehicles } from '../stores/inventory'
import { useControllable } from './useControllable'
import { usePolling } from './usePolling'

export function useCars() {
  const { devices: controllable, refresh: refreshPlan } = useControllable()
  /** False until the cars were asked for once (also when that failed). */
  const loaded = ref(false)

  async function refreshCars() {
    await refreshInventory()
    loaded.value = true
  }
  /** After a change: the cars, the chargers and the plan again. */
  async function refresh() {
    await Promise.all([refreshCars(), refreshPlan()])
  }

  /** The planned charging of a car (its entry in /api/controllable). */
  const planOf = (vehicleId: string): ControllableDevice | null =>
    controllable.value.find(d => d.vehicle_id === vehicleId) ?? null

  usePolling(refreshCars, 60_000)

  return { cars: vehicles, chargers, controllable, loaded, refresh, planOf }
}
