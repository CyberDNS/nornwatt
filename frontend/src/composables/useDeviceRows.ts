// The devices of the live status as DeviceNow rows, by what they are for:
// the one place Home and All devices build their rows, so a device reads
// the same on both.  Cars come from /api/vehicles (useCarRows).
import type { Ref } from 'vue'
import type { Status } from './usePowerFlow'
import type { LiveDevice } from './useLiveDevices'
import type { DeviceNowRow } from '../lib/deviceNow'
import { computed } from 'vue'
import { deviceLink } from '../lib/deviceLinks'
import { nowRow } from '../lib/deviceNow'
import { purposeOf } from '../lib/purposes'
import { useLiveDevices } from './useLiveDevices'

/* eslint-disable @typescript-eslint/no-explicit-any */
export interface DeviceRow { device: LiveDevice, row: DeviceNowRow, to: string }

/** *entries*: /api/controllable, for each device's next planned change. */
export function useDeviceRows(status: Ref<Status | null>, entries: Ref<any[]>) {
  const live = useLiveDevices(status, { primary: true })
  const byPurpose = computed(() => {
    const groups: Record<string, DeviceRow[]> = {}
    for (const d of live.value) {
      const p = purposeOf(d)
      const entry = entries.value.find((c: any) => c.device_id === d.device_id)
      ;(groups[p] ??= []).push({ device: d, row: nowRow(d, p, entry), to: deviceLink(d) })
    }
    return groups
  })
  /** The rows of the devices for *purpose*, in the order of the live status. */
  const rowsOf = (purpose: string): DeviceRow[] => byPurpose.value[purpose] ?? []
  return { live, rowsOf }
}

/** The power a card's devices are drawn against when one has no maximum of
 *  its own: the largest of them, at least 1 kW. */
export const scaleOf = (rows: { row: DeviceNowRow }[]) => Math.max(1000, ...rows.map(r => Math.abs(r.row.powerW)))
