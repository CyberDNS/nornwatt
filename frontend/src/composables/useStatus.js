import { ref, onMounted, onUnmounted } from 'vue'
import { fetchStatus, streamUrl } from '../api.js'
import { setConfigured } from '../lib/colors'

// Bumped whenever the server publishes a new plan (SSE 'plan' event).
// Module-level so every component sees the same signal — watch it to
// refetch plan data the moment the optimizer finishes.
export const planVersion = ref(0)

// True while the server is (re)solving the plan.  Fed by the status
// payload's `planning` flag; markPlanning() sets it optimistically right
// after a plan-affecting edit so the indicator appears instantly instead
// of waiting for the next SSE status push (~3 s).
export const planning = ref(false)
export function markPlanning() { planning.value = true }

// Display name per device id (the config's label), from the last status.
export const deviceLabels = ref({})
export function labelOf(id) { return deviceLabels.value[id] ?? id }

// Polling fallback interval — only active while the SSE stream is down
// (the EventSource reconnects automatically).
const FALLBACK_POLL_MS = 30_000

export function useStatus() {
  const status  = ref(null)
  const loading = ref(true)
  const error   = ref(null)
  let timer = null
  let es = null
  let streamAlive = false

  function setStatus(s) {
    status.value = s
    planning.value = !!s.planning
    deviceLabels.value = Object.fromEntries(
      (s.devices ?? []).map(d => [d.device_id, d.label ?? d.device_id]))
    setConfigured(s.appearance)
  }

  async function refresh() {
    try {
      setStatus(await fetchStatus())
      error.value   = null
    } catch (e) {
      error.value = e.message
    } finally {
      loading.value = false
    }
  }

  onMounted(() => {
    refresh()  // immediate first paint

    // Live updates via Server-Sent Events: the server pushes a fresh status
    // snapshot every ~3 s and a 'plan' event when a new plan is published.
    // Vue reactivity propagates the new data — no component refresh needed.
    try {
      es = new EventSource(streamUrl)
      es.addEventListener('status', (e) => {
        streamAlive   = true
        setStatus(JSON.parse(e.data))
        error.value   = null
        loading.value = false
      })
      es.addEventListener('plan', () => { planVersion.value++ })
      es.onerror = () => { streamAlive = false }  // EventSource auto-reconnects
    } catch {
      es = null
    }

    // Safety net: slow polling that only does work while the stream is down.
    timer = setInterval(() => { if (!streamAlive) refresh() }, FALLBACK_POLL_MS)
  })

  onUnmounted(() => {
    clearInterval(timer)
    es?.close()
  })

  return { status, loading, error, refresh }
}
