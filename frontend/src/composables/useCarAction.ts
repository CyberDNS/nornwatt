// A car action (charge now, stop, a target, a charger): busy while it runs,
// its error, and afterwards the plan marked as being worked out again and the
// page refreshed twice: at once, and shortly after for what the server
// derives on its own (fresh goals and the like).
import { ref } from 'vue'
import { readableError } from '../api'
import { markPlanning } from '../stores/status'

export function useCarAction(refresh: () => void) {
  const busy = ref(false)
  const errMsg = ref<string | null>(null)

  async function run(fn: () => Promise<unknown>): Promise<boolean> {
    busy.value = true
    errMsg.value = null
    try {
      await fn()
      // Every change makes the server plan again: say so at once, without
      // waiting for the next status push.
      markPlanning()
      refresh()
      setTimeout(refresh, 2000)
      return true
    } catch (e) {
      errMsg.value = readableError(e)
      return false
    } finally {
      busy.value = false
    }
  }

  return { busy, errMsg, run }
}
