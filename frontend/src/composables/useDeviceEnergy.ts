// What every device took and gave since midnight, for the device lists.
// One request for all pages that show it, refreshed every five minutes.
import type { DeviceEnergy } from '../lib/energy'
import { onMounted, onUnmounted, ref } from 'vue'
import { fetchDeviceEnergy } from '../api.js'

const today = ref<Record<string, DeviceEnergy>>({})
let users = 0
let timer: ReturnType<typeof setInterval> | undefined

async function load() {
  try {
    today.value = (await fetchDeviceEnergy())?.devices ?? {}
  } catch { /* keep the last figures */ }
}

export function useDeviceEnergy() {
  onMounted(() => {
    if (users++ === 0) timer = setInterval(load, 5 * 60_000)
    load()
  })
  onUnmounted(() => {
    if (--users === 0) clearInterval(timer)
  })
  return { today }
}
