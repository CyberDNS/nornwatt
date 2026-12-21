// What every device Nornwatt plans is planned to do (/api/controllable): one
// request for all pages and components that show it, refreshed every minute
// and the moment the server publishes a new plan.
import type { ControllableDevice } from '../api'
import { effectScope, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchControllable } from '../api'
import { planVersion } from '../stores/status'

const REFRESH_MS = 60_000

const devices = ref<ControllableDevice[]>([])
/** False until the first answer (or failure). */
const loaded = ref(false)
/** When the plan was last read: "coming next" counts from it. */
const now = ref(new Date())

let users = 0
let timer: ReturnType<typeof setInterval> | undefined
let scope: ReturnType<typeof effectScope> | undefined
let pending: Promise<void> | null = null

function load(): Promise<void> {
  pending ??= (async () => {
    try {
      devices.value = (await fetchControllable())?.devices ?? []
    } catch { /* keep the last plan */ } finally {
      now.value = new Date()
      loaded.value = true
      pending = null
    }
  })()
  return pending
}

export function useControllable() {
  onMounted(() => {
    if (users++ === 0) {
      timer = setInterval(load, REFRESH_MS)
      // Of its own scope: it outlives the component that happened to be first.
      scope = effectScope(true)
      scope.run(() => watch(planVersion, load))
    }
    load()
  })
  onUnmounted(() => {
    if (--users === 0) {
      clearInterval(timer)
      scope?.stop()
    }
  })
  /** The entry of a device (by device id) or of a car (by vehicle id). */
  const entryOf = (id: string): ControllableDevice | undefined =>
    devices.value.find(d => d.vehicle_id === id) ?? devices.value.find(d => d.device_id === id)
  return { devices, loaded, now, refresh: load, entryOf }
}
