// Past data from Home Assistant (core/history_import) for the device of a
// form: the state of its import, and starting, repeating and removing it.
import type { HistoryImportStatus } from '../api'
import { onMounted, ref } from 'vue'
import { fetchHistoryImport, readableError, removeHistoryImport, runHistoryImport } from '../api'
import { t } from '../i18n'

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

/** How a state of the import reads, and the pill it gets (null: an unknown state). */
export function importState(state: string): { text: string, pill: string } | null {
  const states: Record<string, () => { text: string, pill: string }> = {
    imported: () => ({ text: t('settings.history.state.imported'), pill: 'pill-ok' }),
    waiting: () => ({ text: t('settings.history.state.waiting'), pill: 'pill-warn' }),
    pending: () => ({ text: t('settings.history.state.pending'), pill: 'pill-warn' }),
    refused: () => ({ text: t('settings.history.state.refused'), pill: 'pill-off' }),
    removed: () => ({ text: t('settings.history.state.removed'), pill: 'pill-off' }),
    nothing: () => ({ text: t('settings.history.state.nothing'), pill: 'pill-off' }),
    error: () => ({ text: t('settings.history.state.error'), pill: 'pill-off' }),
  }
  return states[state]?.() ?? null
}
