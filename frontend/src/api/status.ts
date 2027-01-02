// The live state of the house: status, version, colours, alerts, energy and
// the timelines.
import type { AlertsPayload } from '../lib/alerts'
import type { Appearance } from '../lib/colors'
import type { DeviceEnergy } from '../lib/energy'
import type { GroupTimeline, TimelineData, TimelineView } from '../lib/timeline/types'
import type { EnergyResponse, Status, VersionInfo } from './types'
import { apiBase, call } from './client'

export const fetchStatus = () => call<Status>('/api/status')
export const fetchVersion = () => call<VersionInfo>('/api/version')
export const fetchAppearance = () => call<Appearance>('/api/appearance')
/** The installation's time zone, currency, units, language and country, each with its source. */
export const fetchRegional = () => call<unknown>('/api/regional')
export const streamUrl = apiBase + '/api/stream'

/** Where the energy of a period came from and went (default: today so far). */
export const fetchEnergy = (start?: Date, end?: Date) => {
  const q = new URLSearchParams()
  if (start) q.set('start', start.toISOString())
  if (end) q.set('end', end.toISOString())
  return call<EnergyResponse>('/api/energy' + (q.size ? `?${q}` : ''))
}
/** Energy per device since local midnight, or over the last *hours*. */
export const fetchDeviceEnergy = (hours: number | null = null) =>
  call<{ devices?: Record<string, DeviceEnergy> }>('/api/devices/energy' + (hours != null ? `?hours=${hours}` : ''))
export const fetchAlerts = (hours = 168) => call<AlertsPayload>(`/api/alerts?hours=${hours}`)

/** One device on one time axis: measured, plan and outlook with their prices. */
export const fetchTimeline = (id: string, view: TimelineView) =>
  call<TimelineData>(`/api/devices/${encodeURIComponent(id)}/timeline?view=${encodeURIComponent(view)}`)
export const fetchGroupTimeline = (ids: string[], view: TimelineView) =>
  call<GroupTimeline>(`/api/timeline/group?devices=${ids.map(encodeURIComponent).join(',')}&view=${encodeURIComponent(view)}`)
/** The whole house on one time axis (the Home page). */
export const fetchHouseTimeline = (view: TimelineView, signal?: AbortSignal) =>
  call<TimelineData>(`/api/timeline/house?view=${encodeURIComponent(view)}`, { signal })
