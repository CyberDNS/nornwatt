// Past data from Home Assistant (core/history_import) for the device of a
// form: the state of its import, and starting, repeating and removing it.
import type { HistoryImportStatus } from '../api'
import { onMounted, ref } from 'vue'
import { fetchHistoryImport, readableError, removeHistoryImport, runHistoryImport } from '../api'

/** *deviceId*: the stored device with a `history:`; null: nothing to read (a new one, or none configured). */
export function useHistoryImport(deviceId: string | null) {
  const status = ref<HistoryImportStatus | null>(null)
  const busy = ref(false)

  async function load() {
    if (!deviceId) return
    try { status.value = await fetchHistoryImport(deviceId) } catch { status.value = null }
  }
  async function act(fn: (id: string) => Promise<HistoryImportStatus>, id: string) {
    busy.value = true
    try { status.value = await fn(id) } catch (e) {
      status.value = { ...(status.value ?? {}), state: 'error', message: readableError(e) }
    } finally { busy.value = false }
  }
  onMounted(load)

  return {
    status, busy,
    run: (id: string) => act(runHistoryImport, id),
    remove: (id: string) => act(removeHistoryImport, id),
  }
}

/** How a state of the import reads, and the pill it gets. */
export const IMPORT_STATES: Record<string, { text: string, pill: string }> = {
  imported: { text: 'Imported', pill: 'pill-ok' },
  waiting: { text: 'Waiting', pill: 'pill-warn' },
  pending: { text: 'Pending', pill: 'pill-warn' },
  refused: { text: 'Not imported', pill: 'pill-off' },
  removed: { text: 'Removed', pill: 'pill-off' },
  nothing: { text: 'Nothing to import', pill: 'pill-off' },
  error: { text: 'Error', pill: 'pill-off' },
}
