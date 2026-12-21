// What Nornwatt learned (the models), how well the forecasts worked, and the
// past data imported from Home Assistant.
import type { AccuracyData } from '../lib/forecastAccuracy'
import type { LearnedEntry } from '../lib/learned/types'
import type { Ok } from './types'
import { call } from './client'

/** `{ summary: true }`: status and model parameters only (no chart data);
 *  `{ deviceId }`: only that device's models. */
export const fetchLearned = ({ summary = false, deviceId = null }: { summary?: boolean, deviceId?: string | null } = {}) => {
  const q = new URLSearchParams()
  if (summary) q.set('summary', 'true')
  if (deviceId != null) q.set('device_id', deviceId)
  return call<LearnedEntry[]>(q.size ? `/api/learned?${q}` : '/api/learned')
}
export const refitLearned = (id: string) => call<Ok>(`/api/learned/${encodeURIComponent(id)}/refit`, { method: 'POST' })
/** How well the forecasts the planner used worked, over the last *days* days. */
export const fetchForecastAccuracy = (days: number) => call<AccuracyData>(`/api/forecast/accuracy?days=${days}`)

/** The state of a device's import of past data (core/history_import). */
export interface HistoryImportStatus {
  /** A `history:` is configured for the device. */
  configured?: boolean
  state?: string
  message?: string | null
  [key: string]: unknown
}
const historyImport = (id: string) => `/api/history/import/${encodeURIComponent(id)}`
export const fetchHistoryImport = (id: string) => call<HistoryImportStatus>(historyImport(id))
export const runHistoryImport = (id: string) => call<HistoryImportStatus>(historyImport(id), { method: 'POST' })
export const removeHistoryImport = (id: string) => call<HistoryImportStatus>(historyImport(id), { method: 'DELETE' })
