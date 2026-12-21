// A group of devices on its page (Heating & cooling, Appliances, Batteries):
// each device as one row as on Home, what the plan changes next, the devices
// of the timeline and the ones that can have saved something.
import type { ControllableDevice } from '../api'
import type { DeviceNowRow } from '../lib/deviceNow'
import type { Upcoming } from '../lib/comingNext'
import type { LiveDevice } from './useLiveDevices'
import { computed } from 'vue'
import { deviceLink } from '../lib/deviceLinks'
import { controlLevel } from '../lib/purposes'
import { labelOf } from '../stores/status'
import { useControllable } from './useControllable'
import { scaleOf } from './useDeviceRows'
import { useLiveDevices } from './useLiveDevices'
import { injectStatus } from './useStatus'

export interface DeviceGroupOptions {
  /** Which devices of the live status belong to the group. */
  filter: (device: LiveDevice) => boolean
  /** A device as its row (lib/deviceNow), with its entry of /api/controllable. */
  nowRow: (device: LiveDevice, entry: ControllableDevice | undefined, now: Date) => DeviceNowRow
  /** The planned changes of the group: of all planned devices, the ids of
   *  the group's devices and of those Nornwatt plans, from *now*. */
  comingNext: (entries: ControllableDevice[], ids: { all: string[], planned: string[] }, now: Date)
    => { items: Upcoming[], more: number }
}

export function useDeviceGroup(options: DeviceGroupOptions) {
  const status = injectStatus()
  const all = useLiveDevices(status, { primary: true })
  const { devices: controllable, loaded: planLoaded, now, entryOf } = useControllable()

  const live = computed(() => all.value.filter(options.filter))
  /** The devices Nornwatt plans: only they can have saved something. */
  const planned = computed(() => live.value.filter(d => controlLevel(d) !== 'measured'))

  const rows = computed(() => live.value.map(d => ({
    row: options.nowRow(d, entryOf(d.device_id), now.value), to: deviceLink(d),
  })))
  /** The bars are drawn against the largest device, at least 1 kW (as on Home). */
  const scale = computed(() => scaleOf(rows.value))
  const coming = computed(() => options.comingNext(controllable.value, {
    all: live.value.map(d => d.device_id), planned: planned.value.map(d => d.device_id),
  }, now.value))

  const timelineDevices = computed(() => live.value.map(d => ({ device_id: d.device_id, category: d.category, label: d.label })))
  const savedMembers = computed(() => planned.value.map(d => ({
    id: d.device_id, label: labelOf(d.device_id), to: deviceLink(d) + '#saved', anchor: 'saved-' + d.device_id,
  })))
  /** The status is there (so "no devices" can be said). */
  const statusLoaded = computed(() => status.value != null)

  return { live, planned, rows, scale, coming, timelineDevices, savedMembers, now, planLoaded, statusLoaded }
}

