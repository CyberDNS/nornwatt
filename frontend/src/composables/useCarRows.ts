// The cars as DeviceNow rows (Home and the Cars page): each car with its
// charger's power from the live status (streamed, as fresh as the rest of
// the page, else what /api/vehicles said), and the guest car.
import type { Ref } from 'vue'
import type { Status } from './usePowerFlow'
import type { DeviceNowRow } from '../lib/deviceNow'
import { computed } from 'vue'
import { carNow, guestNow } from '../lib/deviceNow'
import { useLiveDevices } from './useLiveDevices'

/* eslint-disable @typescript-eslint/no-explicit-any */
export interface CarRow { ev: any, row: DeviceNowRow, to: string }

export const carLink = (id: string) => '/cars/' + encodeURIComponent(id)

/** *entries*: /api/controllable, for each car's next planned change. */
export function useCarRows(status: Ref<Status | null>, cars: Ref<any[]>, chargers: Ref<any[]>, entries: Ref<any[]>) {
  const live = useLiveDevices(status, { primary: true })
  const chargerPowerW = (id: string | null | undefined) =>
    id ? live.value.find(d => d.device_id === id)?.power_w ?? undefined : undefined
  const entry = (id: string) =>
    entries.value.find((c: any) => c.vehicle_id === id) ?? entries.value.find((c: any) => c.device_id === id)

  const carRows = computed<CarRow[]>(() => cars.value.map((ev: any) => ({
    ev,
    row: carNow(ev.charger_id && ev.connected
      ? { ...ev, power_w: chargerPowerW(ev.charger_id) ?? ev.power_w }
      : ev, entry(ev.vehicle_id)),
    to: carLink(ev.vehicle_id),
  })))
  /** The guest car (null without a charger); ``plugged``: it is plugged in. */
  const guest = computed(() => chargers.value.length
    ? { row: guestNow(chargers.value, chargerPowerW), plugged: chargers.value.some((c: any) => c.session?.guest) }
    : null)

  return { carRows, guest }
}
