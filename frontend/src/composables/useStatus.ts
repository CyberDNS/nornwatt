// The live status of the house: one snapshot for the whole app, pushed by
// the server.  App.vue creates it (useStatus) and provides it; every other
// component reads it with injectStatus().
import type { InjectionKey, Ref } from 'vue'
import type { Status } from '../api'
import { inject, onMounted, onUnmounted, provide, ref } from 'vue'
import { fetchStatus, readableError, streamUrl } from '../api'
import { setCurrency } from '../lib/money'
import { setConfigured } from '../stores/appearance'
import { deviceLabels, planning, planVersion } from '../stores/status'

// Polling fallback interval — only active while the SSE stream is down
// (the EventSource reconnects automatically).
const FALLBACK_POLL_MS = 30_000

export interface StatusContext {
  status: Ref<Status | null>
  /** Why the status could not be read (the server is not reachable). */
  error: Ref<string | null>
  refresh: () => Promise<void>
}

export const STATUS: InjectionKey<StatusContext> = Symbol('status')

export function useStatus(): StatusContext & { loading: Ref<boolean> } {
  const status = ref<Status | null>(null)
  const loading = ref(true)
  const error = ref<string | null>(null)
  let timer: ReturnType<typeof setInterval> | undefined
  let es: EventSource | null = null
  let streamAlive = false

  function setStatus(s: Status) {
    status.value = s
    planning.value = !!s.planning
    deviceLabels.value = Object.fromEntries(
      (s.devices ?? []).map(d => [d.device_id, d.label ?? d.device_id]))
    setConfigured(s.appearance)
    setCurrency(s.currency)
  }

  async function refresh() {
    try {
      setStatus(await fetchStatus())
      error.value = null
    } catch (e) {
      error.value = readableError(e)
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
        streamAlive = true
        setStatus(JSON.parse((e as MessageEvent<string>).data))
        error.value = null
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

/** Makes the status available to every component below (App.vue). */
export function provideStatus(ctx: StatusContext): void {
  provide(STATUS, { status: ctx.status, error: ctx.error, refresh: ctx.refresh })
}

function context(): StatusContext {
  // Outside the app (a component mounted alone): no status, nothing to refresh.
  return inject(STATUS, () => ({ status: ref(null), error: ref(null), refresh: async () => {} }), true)
}

/** The live status (null until the first answer). */
export const injectStatus = (): Ref<Status | null> => context().status
/** Why the status could not be read, or null. */
export const injectStatusError = (): Ref<string | null> => context().error
/** Reads the status again now (after a change that it shows). */
export const injectRefresh = (): (() => Promise<void>) => context().refresh
