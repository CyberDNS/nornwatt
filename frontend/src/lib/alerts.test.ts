import { describe, expect, it } from 'vitest'
import type { Alert } from './alerts'
import { alertDuration, atLeast, bannerAlerts, deviceHealth, fmtDuration } from './alerts'

const alert = (over: Partial<Alert>): Alert => ({
  key: 'device_unavailable.meter', kind: 'device_unavailable', severity: 'warning',
  title: 'Meter is not responding', message: '', device_id: 'meter', link: '/devices/meter',
  since: '2026-11-30T12:00:00+00:00', raised_at: '2026-11-30T12:05:00+00:00', cleared_at: null, active: true,
  ...over,
})

describe('alerts', () => {
  it('orders severities', () => {
    expect(atLeast('critical', 'warning')).toBe(true)
    expect(atLeast('warning', 'warning')).toBe(true)
    expect(atLeast('info', 'warning')).toBe(false)
  })

  it('shows warnings and critical alerts as banners, not infos or the broken configuration', () => {
    const active = [
      alert({ key: 'a', severity: 'critical' }),
      alert({ key: 'b', severity: 'info' }),
      alert({ key: 'configuration_needed', kind: 'configuration_needed', severity: 'critical' }),
      alert({ key: 'c' }),
    ]
    expect(bannerAlerts({ count: 4, severity: 'critical', active }).map(a => a.key)).toEqual(['a', 'c'])
    expect(bannerAlerts(null)).toEqual([])
  })

  it('words durations', () => {
    expect(fmtDuration(45_000)).toBe('45 s')
    expect(fmtDuration(12 * 60_000)).toBe('12 min')
    expect(fmtDuration(2 * 3600_000)).toBe('2 h')
    expect(fmtDuration(200 * 60_000)).toBe('3 h 20 min')
    expect(fmtDuration(52 * 3600_000)).toBe('2 d 4 h')
    expect(alertDuration(alert({ cleared_at: '2026-11-30T13:30:00+00:00' }))).toBe('1 h 30 min')
    expect(alertDuration(alert({}), Date.parse('2026-11-30T12:10:00+00:00'))).toBe('10 min')
  })

  it('lists per device what is watched, the devices with an alert first', () => {
    const catalog = [
      { key: 'planning', kind: 'planning', name: 'Planning fails', device_id: null },
      { key: 'device_unavailable.pv', kind: 'device_unavailable', name: 'PV not responding', device_id: 'pv' },
      { key: 'device_unavailable.meter', kind: 'device_unavailable', name: 'Meter not responding', device_id: 'meter' },
      { key: 'not_following.battery', kind: 'not_following', name: 'Battery not following', device_id: 'battery' },
      { key: 'connection.mqtt', kind: 'connection', name: 'The MQTT broker not connected', device_id: 'mqtt' },
    ]
    const labels: Record<string, string> = { pv: 'PV', meter: 'Meter', battery: 'Battery' }
    const rows = deviceHealth(catalog, [alert({})], id => labels[id] ?? id, new Set(['pv', 'meter', 'battery']))

    expect(rows.map(r => r.device_id)).toEqual(['meter', 'battery', 'pv'])
    expect(rows[0].alerts).toHaveLength(1)
    expect(rows[1].watched).toEqual(['not following'])
  })
})
