// What the plan changes next, across every device Nornwatt runs, in time
// order: from the plan steps of /api/controllable, each change of what a
// device does (a change of mode within charging or within discharging is
// not one), in the same words as the next change on Home.
import type { ControllableDevice, PlanStep } from '../api'
import { deviceLink } from './deviceLinks'
import { activity, changeText } from './deviceNow'
import { t } from '../i18n'
import { fmt } from './format'

export interface Upcoming {
  at: Date
  deviceId: string
  label: string
  /** The device's page. */
  to: string
  /** What changes: "starts charging from the grid at 4 kW", "stops charging". */
  text: string
  /** Why the plan does it (the step's reason). */
  reason: string | null
}

/** By default the next 24 hours, at most 10 changes. */
export const COMING_HOURS = 24
export const COMING_MAX = 10

/** A change with the power of its step: "starts charging at 4 kW"
 *  (the change alone without power). */
function atPower(change: string, kw: number | null | undefined): string {
  const v = Math.abs(kw ?? 0)
  if (v < 0.05) return change
  return t('devices.change.atPower', { change, power: fmt(v, v < 10 ? 1 : 0) })
}

/** Every change of one device's plan after *now* and before *until*. */
function changesOf(d: ControllableDevice, now: Date, until: Date): Upcoming[] {
  const steps: PlanStep[] = [...(d?.plan?.steps ?? [])]
    .sort((a, b) => new Date(a.ts).getTime() - new Date(b.ts).getTime())
  if (!steps.length) return []
  const ms = (s: PlanStep) => new Date(s.ts).getTime()
  // The active step: the last one that has started; what the device does now.
  let i = -1
  while (i + 1 < steps.length && ms(steps[i + 1]) <= now.getTime()) i++
  let mode: string | null = i >= 0 ? steps[i].mode : (d.plan?.current_mode ?? null)
  const out: Upcoming[] = []
  for (i = Math.max(i + 1, 0); i < steps.length; i++) {
    const s = steps[i]
    if (ms(s) >= until.getTime()) break
    if (ms(s) <= now.getTime() || activity(s.mode) === activity(mode)) continue
    const starts = activity(s.mode) !== 'off'
    out.push({
      at: new Date(s.ts),
      deviceId: d.vehicle_id ?? d.device_id,
      label: d.label ?? d.device_id,
      to: deviceLink({ device_id: d.vehicle_id ?? d.device_id, category: d.category }),
      text: starts ? atPower(changeText(s.mode, mode), s.planned_kw) : changeText(s.mode, mode),
      reason: s.reason ?? null,
    })
    mode = s.mode
  }
  return out
}

/** The plan's changes of all *devices* (entries of /api/controllable) in
 *  the next *hours*, in time order (devices by name within a step), the
 *  first *max*; ``more``: how many more there are in that time. */
export function comingNext(
  devices: ControllableDevice[], now: Date = new Date(), hours = COMING_HOURS, max = COMING_MAX,
): { items: Upcoming[], more: number } {
  const until = new Date(now.getTime() + hours * 3_600_000)
  const all = devices.flatMap(d => changesOf(d, now, until))
    .sort((a, b) => a.at.getTime() - b.at.getTime() || a.label.localeCompare(b.label))
  return { items: all.slice(0, max), more: Math.max(0, all.length - max) }
}

/** Whether an entry of /api/controllable is a car. */
export const isCar = (d: ControllableDevice): boolean => d?.vehicle_id != null || d?.category === 'vehicle'

/** The planned changes of the cars only. */
export function carsComingNext(devices: ControllableDevice[], now: Date = new Date(), hours = COMING_HOURS, max = COMING_MAX) {
  return comingNext(devices.filter(isCar), now, hours, max)
}

/** Whether an entry of /api/controllable is a battery. */
export const isBattery = (d: ControllableDevice): boolean => !isCar(d) && d?.category === 'battery'

/** The planned changes of the batteries only. */
export function batteriesComingNext(devices: ControllableDevice[], now: Date = new Date(), hours = COMING_HOURS, max = COMING_MAX) {
  return comingNext(devices.filter(isBattery), now, hours, max)
}

/** The planned changes of the given devices only (the heating and cooling
 *  devices of their page): a device that is only measured has no plan. */
export function devicesComingNext(
  devices: ControllableDevice[], ids: string[], now: Date = new Date(), hours = COMING_HOURS, max = COMING_MAX,
) {
  return comingNext(devices.filter(d => !isCar(d) && ids.includes(d.device_id)), now, hours, max)
}

/** The planned changes of the appliances only: the entries of /api/controllable
 *  whose device is one of *applianceIds* (a car, a battery or a heating device
 *  is not one; a measured-only appliance has no plan, so no entries). */
export function appliancesComingNext(
  devices: ControllableDevice[], applianceIds: Iterable<string>, now: Date = new Date(), hours = COMING_HOURS, max = COMING_MAX,
) {
  const ids = new Set(applianceIds)
  return comingNext(devices.filter(d => !isCar(d) && ids.has(d.device_id)), now, hours, max)
}
