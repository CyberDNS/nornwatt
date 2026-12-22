// Alerts of the health checks (core/alerts.py, GET /api/alerts): what they
// look like and how they are worded in the UI.
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { fmtDuration } from './format'

export type Severity = 'info' | 'warning' | 'critical'

export interface Alert {
  key: string
  kind: string
  severity: Severity
  /** One sentence that stands alone. */
  title: string
  /** What is behind it and what to do. */
  message: string
  device_id: string | null
  /** Page of the app that helps. */
  link: string | null
  /** When the problem was first seen. */
  since: string
  raised_at: string
  cleared_at: string | null
  active: boolean
}

/** The active alerts as the status payload carries them. */
export interface AlertSummary {
  count: number
  severity: Severity | null
  active: Alert[]
}

export interface AlertDef {
  key: string
  kind: string
  name: string
  device_id: string | null
}

export interface AlertChannels {
  homeassistant: { min_severity: Severity } | null
  push: { target: string, min_severity: Severity } | null
  mqtt: boolean
}

export interface AlertsPayload extends AlertSummary {
  history: Alert[]
  catalog: AlertDef[]
  channels: AlertChannels
}

const RANK: Record<Severity, number> = { info: 0, warning: 1, critical: 2 }

export const severityLabel = (s: Severity): string => ({
  info: t('alerts.severity.info'), warning: t('alerts.severity.warning'), critical: t('alerts.severity.critical'),
})[s]
/** "… and above", as the channels are configured. */
export const severityFrom = (s: Severity): string => ({
  info: t('alerts.severityFrom.info'), warning: t('alerts.severityFrom.warning'), critical: t('alerts.severityFrom.critical'),
})[s]
export const SEVERITY_PILL: Record<Severity, string> = { info: 'pill-off', warning: 'pill-warn', critical: 'pill-bad' }

export function atLeast(severity: Severity, minimum: Severity): boolean {
  return RANK[severity] >= RANK[minimum]
}

/** The alerts shown as a banner on every page: warnings and critical ones.
 *  Infos are on the Alerts page only.  A broken configuration has its own
 *  banner, with the list of problems and the way to fix them. */
export function bannerAlerts(summary: AlertSummary | null | undefined): Alert[] {
  return (summary?.active ?? []).filter(a => atLeast(a.severity, 'warning') && a.kind !== 'configuration_needed')
}

export { fmtDuration }

export function alertDuration(alert: Alert, now = Date.now()): string {
  const end = alert.cleared_at ? new Date(alert.cleared_at).getTime() : now
  return fmtDuration(end - new Date(alert.since).getTime())
}

export interface DeviceHealthRow {
  device_id: string
  label: string
  /** What is watched for this device ("not responding", "not following"). */
  watched: string[]
  alerts: Alert[]
}

/** Per device: what is watched and what is wrong right now.  Devices nothing
 *  is watched for (in "Devices without alerts") are left out. */
export function deviceHealth(
  catalog: AlertDef[], active: Alert[], labelOf: (id: string) => string, deviceIds: Set<string>,
): DeviceHealthRow[] {
  const rows = new Map<string, DeviceHealthRow>()
  for (const def of catalog) {
    if (!def.device_id || !deviceIds.has(def.device_id)) continue
    const label = labelOf(def.device_id)
    const row = rows.get(def.device_id) ?? { device_id: def.device_id, label, watched: [], alerts: [] }
    // "SMA Battery not responding" → "not responding"
    const name = backendText(def.name)
    row.watched.push(name.startsWith(label) ? name.slice(label.length).trim() : name)
    rows.set(def.device_id, row)
  }
  for (const alert of active) {
    if (alert.device_id) rows.get(alert.device_id)?.alerts.push(alert)
  }
  return [...rows.values()].sort((a, b) =>
    (b.alerts.length ? 1 : 0) - (a.alerts.length ? 1 : 0) || a.label.localeCompare(b.label))
}
