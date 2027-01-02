// A device right now, as one row: what it does (badges), its power (always,
// with a bar against what it can draw), its second figure where it has one
// (a charge level, a temperature) and what the plan changes next.  The same
// row for a battery, a car, a heating or cooling load and an appliance, so
// every card of devices reads alike.
import type { Charger, ControllableDevice, DevicePlan, StatusDevice, Vehicle, VehicleGoal } from '../api'
import { t } from '../i18n'
import { fmt, fmtIn, fmtWhen } from './format'

/** A plan mode by its name, as the plan's pill shows it ("charge from
 *  grid"); a mode the UI does not know is shown as the server names it. */
const MODE_NAME: Record<string, () => string> = {
  run: () => t('devices.mode.run'),
  charge_from_grid: () => t('devices.mode.chargeFromGrid'),
  charge_from_pv: () => t('devices.mode.chargeFromPv'),
  charge_phase2: () => t('devices.mode.chargePhase2'),
  force_charging: () => t('devices.mode.forceCharging'),
  discharge: () => t('devices.mode.discharge'),
  grid_feed_in: () => t('devices.mode.gridFeedIn'),
  idle: () => t('devices.mode.idle'),
  standby: () => t('devices.mode.standby'),
  no_plan: () => t('devices.mode.noPlan'),
}

export function modeName(m: string | null | undefined): string {
  if (m == null) return t('devices.mode.unknown')
  return MODE_NAME[m]?.() ?? m.replace(/_/g, ' ')
}

/** A device starting what the plan calls a mode (one that draws or gives power). */
const STARTS: Record<string, () => string> = {
  run: () => t('devices.change.starts.run'),
  charge_from_grid: () => t('devices.change.starts.chargeFromGrid'),
  charge_from_pv: () => t('devices.change.starts.chargeFromPv'),
  charge_phase2: () => t('devices.change.starts.chargePhase2'),
  force_charging: () => t('devices.change.starts.forceCharging'),
  discharge: () => t('devices.change.starts.discharge'),
  grid_feed_in: () => t('devices.change.starts.gridFeedIn'),
}

export type NowKind = 'battery' | 'car' | 'heating' | 'appliance' | 'solar' | 'charger' | 'meter'

/** The look of a badge: what the device does (`on`: draws or gives power,
 *  `off`: does nothing), or a fact about it (`info`, `muted`, `warn`: a
 *  device that does not answer). */
export type BadgeTone = 'on' | 'off' | 'info' | 'muted' | 'warn'
export type BadgeIcon = 'charge' | 'discharge' | 'heat' | 'cool' | 'run' | 'idle' | 'plug' | 'unplug'
  | 'sun' | 'import' | 'export' | 'alert' | 'observe' | 'through' | 'calculated' | 'estimated'

export interface Badge { text: string, tone: BadgeTone, icon: BadgeIcon }

export interface DeviceNowRow {
  id: string
  label: string
  kind: NowKind
  /** What it does now, and facts about it ("Charging", "Plugged in · Garage"). */
  badges: Badge[]
  /** Whether it draws or gives power now. */
  active: boolean
  /** Its power (W, + = draws or charges, − = gives); always shown. */
  powerW: number
  /** A consumer without a meter: the power is what its forecast expects. */
  estimated: boolean
  /** No power yet: only an energy meter, whose forecast is still learned. */
  learning: boolean
  /** What it can draw (W), for the bar; null: the card scales its devices to the largest. */
  maxW: number | null
  /** What it can give (W): a battery's bar goes both ways. */
  maxOutW: number | null
  /** The charge level (battery, car), for the second figure. */
  socPct: number | null
  /** A car's target level, marked on its bar. */
  targetPct: number | null
  /** The second figure when it is not a charge level: "19.1 °C". */
  value: string | null
  /** The car's goal: "80 % by 07:00", "charging now to 90 %". */
  goal: string | null
  /** What the plan changes next: "starts charging from the grid 23:29 · in 6 h". */
  next: string | null
  /** A car that will miss its goal: "will miss its goal: 92 % at 08:35 (8 % short)". */
  warning: string | null
}

/** "in 25 min", "in 2 h", "in 3.5 h". */
export function inText(minutes: number): string {
  if (minutes < 60) return t('devices.change.inMinutes', { n: Math.max(1, Math.round(minutes)) })
  const h = minutes / 60
  return t('devices.change.inHours', { n: h < 10 && Math.round(h * 2) % 2 ? fmt(Math.round(h * 2) / 2, 1) : fmt(Math.round(h), 0) })
}

const CHARGING = ['charge_from_grid', 'charge_from_pv', 'charge_phase2', 'force_charging']
const GIVING = ['discharge', 'grid_feed_in']

function stopVerb(current: string | null | undefined): string {
  if (current && CHARGING.includes(current)) return t('devices.change.stopsCharging')
  if (current && GIVING.includes(current)) return t('devices.change.stopsDischarging')
  return t('devices.change.goesIdle')
}

/** What a device does in a plan mode (as the server's display_activity):
 *  a change of mode within one of these is not a change. */
export function activity(mode: string | null | undefined): 'charging' | 'giving' | 'running' | 'off' {
  if (mode && CHARGING.includes(mode)) return 'charging'
  if (mode && GIVING.includes(mode)) return 'giving'
  return mode === 'run' ? 'running' : 'off'
}

/** A change of plan in words: "starts charging from the grid", "stops
 *  charging", "goes idle" (from *before*, the mode it leaves). */
export function changeText(mode: string | null | undefined, before: string | null | undefined): string {
  const starts = activity(mode) === 'off' ? undefined : STARTS[mode ?? '']
  return starts ? starts() : stopVerb(before)
}

/** The plan's next change of a controllable entry: "starts charging from
 *  the grid 23:29 · in 6 h", "stops charging 20:29 · in 3 h", "goes idle
 *  20:29 · in 3 h" (a device that was not charging or discharging). */
export function nextChange(entry: Entry, now: Date = new Date()): string | null {
  const n = entry?.plan?.next_change
  if (!n || n.in_minutes == null) return null
  const at = fmtWhen(new Date(now.getTime() + n.in_minutes * 60_000), now)
  return t('devices.change.next', { change: changeText(n.mode, entry?.plan?.current_mode), at, after: inText(n.in_minutes) })
}

/** What a row reads of a device's entry of /api/controllable (where it has one). */
type Entry = (Pick<ControllableDevice, 'max_charge_kw' | 'max_discharge_kw' | 'soc_pct' | 'direction' | 'rated_power_kw'
  | 'current_value' | 'unit'> & { plan?: Partial<DevicePlan> | null }) | null | undefined
/** What a row reads of a car (/api/vehicles). */
type Car = Pick<Vehicle, 'vehicle_id' | 'connected' | 'power_w' | 'charger_label' | 'force_charge' | 'charge_limit_soc_pct'
  | 'max_charge_kw' | 'soc_pct'> & { label?: string, goal?: Partial<VehicleGoal> | null }
/** What the fact badges read of a device. */
type Facts = Pick<StatusDevice, 'available' | 'control' | 'controlled_by' | 'is_virtual'> & { calculated_from?: object | null }
/** What a row reads of a charger (/api/chargers). */
type Box = Pick<Charger, 'plugged'> & { session?: { guest?: boolean } | null }

const W = 10
const kw = (v: unknown) => (typeof v === 'number' && v > 0 ? v * 1000 : null)
const idle = (): Badge => ({ text: t('devices.badge.idle'), tone: 'off', icon: 'idle' })
/** Only an energy meter, its forecast not learned yet: neither idle nor 0 W. */
const learning = (): Badge => ({ text: t('devices.badge.learning'), tone: 'muted', icon: 'estimated' })

function row(d: StatusDevice, kind: NowKind, extra: Partial<DeviceNowRow>): DeviceNowRow {
  return {
    id: d.device_id, label: d.label ?? d.device_id, kind, badges: [], active: false,
    powerW: d.power_w ?? 0, estimated: false, learning: false, maxW: null, maxOutW: null,
    socPct: null, targetPct: null, value: null, goal: null, next: null, warning: null, ...extra,
  }
}

/** A battery: charging or discharging, else idle; its charge level. */
export function batteryNow(d: StatusDevice, entry?: Entry, now?: Date): DeviceNowRow {
  const w = d.power_w ?? 0
  const badge: Badge = w > W
    ? { text: t('devices.badge.charging'), tone: 'on', icon: 'charge' }
    : w < -W ? { text: t('devices.badge.discharging'), tone: 'on', icon: 'discharge' } : idle()
  return row(d, 'battery', {
    badges: [badge], active: Math.abs(w) > W, powerW: w,
    maxW: kw(entry?.max_charge_kw), maxOutW: kw(entry?.max_discharge_kw),
    socPct: d.soc_pct ?? entry?.soc_pct ?? null, next: nextChange(entry, now),
  })
}

/** A heating or cooling load: heating, cooling or running, else idle; its
 *  temperature where it has one. */
export function heatingNow(d: StatusDevice, entry?: Entry, now?: Date): DeviceNowRow {
  const estimated = !!d.is_virtual && d.forecast_power_w != null
  const w = (estimated ? d.forecast_power_w : d.power_w) ?? 0
  const on = w > W
  const badge: Badge = d.learning
    ? learning()
    : !on
      ? idle()
      : entry?.direction === 'reduces'
        ? { text: t('devices.badge.cooling'), tone: 'on', icon: 'cool' }
        : entry?.direction === 'increases'
          ? { text: t('devices.badge.heating'), tone: 'on', icon: 'heat' }
          : { text: t('devices.badge.running'), tone: 'on', icon: 'run' }
  return row(d, 'heating', {
    badges: [badge], active: on, powerW: w, estimated, learning: !!d.learning, maxW: kw(entry?.rated_power_kw),
    value: entry?.current_value != null ? fmtIn(entry.current_value, entry.unit, 1) : null,
    next: nextChange(entry, now),
  })
}

/** An appliance: running, else idle; a consumer without a meter with what
 *  its forecast expects. */
export function applianceNow(d: StatusDevice, entry?: Entry, now?: Date): DeviceNowRow {
  const estimated = !!d.is_virtual && d.forecast_power_w != null
  const w = (estimated ? d.forecast_power_w : d.power_w) ?? 0
  const on = w > 5
  return row(d, 'appliance', {
    badges: [d.learning ? learning() : on ? { text: t('devices.badge.running'), tone: 'on', icon: 'run' } : idle()],
    active: on, powerW: w, estimated, learning: !!d.learning,
    next: nextChange(entry, now),
  })
}

/** A plugged-in car the plan cannot bring to its goal by the deadline (one
 *  percent short or more): what it will reach and how much is missing. */
export function carWillMiss(ev: Pick<Car, 'connected' | 'force_charge' | 'goal'>, now: Date = new Date()): string | null {
  const expected = ev.goal?.expected_soc_pct
  const short = ev.goal?.target_soc_pct != null && typeof expected === 'number' ? ev.goal.target_soc_pct - expected : 0
  return ev.connected && !ev.force_charge && short >= 1
    ? t('devices.car.willMiss', { pct: fmt(expected, 0), at: fmtWhen(ev.goal?.target_by ?? now, now), short: fmt(short, 0) })
    : null
}

/** A car (/api/vehicles): charging, plugged in (where) or not; its charge
 *  level and target; its goal and, plugged in, the plan's next change. */
export function carNow(ev: Car, entry?: Entry, now: Date = new Date()): DeviceNowRow {
  const w = ev.power_w ?? 0
  const charging = w > 50
  const badges: Badge[] = []
  if (charging) badges.push({ text: t('devices.badge.charging'), tone: 'on', icon: 'charge' })
  badges.push(ev.connected
    ? { text: ev.charger_label ?? t('devices.badge.pluggedIn'), tone: 'info', icon: 'plug' }
    : { text: t('devices.badge.notPluggedIn'), tone: 'muted', icon: 'unplug' })
  const force = ev.force_charge ? ev.force_charge.target_soc_pct ?? ev.charge_limit_soc_pct ?? null : null
  const goal = ev.force_charge
    ? t('devices.car.chargingNowTo', { pct: fmt(force, 0) })
    : ev.goal?.target_soc_pct != null && ev.goal?.target_by
      ? t('devices.car.goal', { pct: fmt(ev.goal.target_soc_pct, 0), by: fmtWhen(ev.goal.target_by, now) })
      : null
  const warning = carWillMiss(ev, now)
  return {
    id: ev.vehicle_id, label: ev.label ?? ev.vehicle_id, kind: 'car', badges, active: charging,
    powerW: w, estimated: false, learning: false, maxW: kw(ev.max_charge_kw), maxOutW: null,
    socPct: ev.soc_pct ?? null, targetPct: force ?? ev.goal?.target_soc_pct ?? null, value: null, goal, warning,
    next: ev.connected && !ev.force_charge ? nextChange(entry, now) : null,
  }
}

/** A solar system: producing, else idle; its power as produced power. */
export function solarNow(d: StatusDevice): DeviceNowRow {
  const w = Math.abs(d.power_w ?? 0)
  const on = w > W
  return row(d, 'solar', {
    badges: [on ? { text: t('devices.badge.producing'), tone: 'on', icon: 'sun' } : idle()], active: on, powerW: -w,
  })
}

/** A charger no car of the house is plugged in at (/api/chargers: *box*):
 *  charging, else idle, and who is plugged in.  A free charger answers
 *  nothing: that is not a fault (see factBadges). */
export function chargerNow(d: StatusDevice, box?: Box | null): DeviceNowRow {
  const w = d.power_w ?? 0
  const charging = w > 50
  const badges: Badge[] = [charging ? { text: t('devices.badge.charging'), tone: 'on', icon: 'charge' } : idle()]
  if (box) {
    badges.push(!box.plugged
      ? { text: t('devices.badge.noCarPluggedIn'), tone: 'muted', icon: 'unplug' }
      : box.session?.guest
        ? { text: t('devices.badge.guestCarPluggedIn'), tone: 'info', icon: 'plug' }
        : { text: t('devices.badge.carPluggedIn'), tone: 'info', icon: 'plug' })
  }
  return row(d, 'charger', { badges, active: charging, powerW: w })
}

/** A meter (+ = imports, − = exports) or a sensor: what it measures. */
export function meterNow(d: StatusDevice): DeviceNowRow {
  const w = d.power_w ?? 0
  const badges: Badge[] = d.category !== 'meter' || d.power_w == null
    ? []
    : w > W
      ? [{ text: t('devices.badge.importing'), tone: 'on', icon: 'import' }]
      : w < -W ? [{ text: t('devices.badge.exporting'), tone: 'on', icon: 'export' }] : [idle()]
  return row(d, 'meter', { badges, active: Math.abs(w) > W, powerW: w })
}

/** A device of the live status as its row, by what it is for (a car comes
 *  from /api/vehicles: carNow).  *entry*: its /api/controllable entry. */
export function nowRow(d: StatusDevice, purpose: string, entry?: Entry, now?: Date): DeviceNowRow {
  switch (purpose) {
    case 'generation': return solarNow(d)
    case 'storage': return batteryNow(d, entry, now)
    case 'heating_cooling': return heatingNow(d, entry, now)
    case 'metering': return meterNow(d)
    case 'mobility': return d.category === 'charger' ? chargerNow(d) : applianceNow(d, entry, now)
    default: return applianceNow(d, entry, now)
  }
}

/** The facts about a device the row of the full list adds to what it does:
 *  it does not answer (not when it rests: a charger without a car), Nornwatt
 *  only observes it, it is switched through another device, it is
 *  calculated, it has no meter of its own.  *labelOf*: a device's name. */
export function factBadges(d: Facts, opts: { resting?: boolean, labelOf?: (id: string) => string } = {}): Badge[] {
  const facts: Badge[] = []
  if (d.available === false && !opts.resting) facts.push({ text: t('devices.badge.notResponding'), tone: 'warn', icon: 'alert' })
  if (d.control === 'observe') facts.push({ text: t('devices.badge.observing'), tone: 'muted', icon: 'observe' })
  if (d.controlled_by) {
    const name = opts.labelOf?.(d.controlled_by) ?? d.controlled_by
    facts.push({ text: t('devices.badge.through', { name }), tone: 'muted', icon: 'through' })
  }
  if (d.calculated_from) facts.push({ text: t('devices.badge.calculated'), tone: 'muted', icon: 'calculated' })
  else if (d.is_virtual) facts.push({ text: t('devices.badge.noMeter'), tone: 'muted', icon: 'estimated' })
  return facts
}

/** *r* with *facts* after what it does. */
export const withFacts = (r: DeviceNowRow, facts: Badge[]): DeviceNowRow =>
  (facts.length ? { ...r, badges: [...r.badges, ...facts] } : r)

/** The guest car: where it is (plugged in at a charger, expected at one at
 *  the next plug-in, or not here) and its power while it is plugged in.
 *  *powerW*: the live power of a charger, if the status has it. */
export function guestNow(chargers: Charger[], powerW?: (chargerId: string) => number | undefined): DeviceNowRow {
  const at = chargers.find(c => c.session?.guest)
  const expected = at ? null : chargers.find(c => !c.session && c.next_vehicle === 'guest')
  const w = at ? powerW?.(at.charger_id) ?? at.power_w ?? 0 : 0
  const charging = w > 50
  const badges: Badge[] = []
  if (charging) badges.push({ text: t('devices.badge.charging'), tone: 'on', icon: 'charge' })
  badges.push(at
    ? { text: at.label, tone: 'info', icon: 'plug' }
    : expected
      ? { text: t('devices.badge.expectedAt', { charger: expected.label }), tone: 'muted', icon: 'plug' }
      : { text: t('devices.badge.notHere'), tone: 'muted', icon: 'unplug' })
  return {
    id: 'guest', label: t('devices.car.guest'), kind: 'car', active: charging, powerW: w, estimated: false, learning: false, badges,
    maxW: null, maxOutW: null, socPct: null, targetPct: null, value: null, goal: null, next: null, warning: null,
  }
}

/** The power bar of a row: how much of its scale it fills (0..1), and to
 *  which side (a battery giving power fills to the left).  Without a
 *  maximum of its own a row is scaled to *fallbackW* (the largest power in
 *  its card). */
export function powerBar(r: DeviceNowRow, fallbackW: number): { share: number, out: boolean, twoWay: boolean } {
  const out = r.powerW < 0
  const max = (out ? r.maxOutW ?? r.maxW : r.maxW) ?? fallbackW
  const share = max > 0 ? Math.min(Math.abs(r.powerW) / max, 1) : 0
  return { share: Math.abs(r.powerW) > W ? Math.max(share, 0.04) : 0, out, twoWay: r.kind === 'battery' }
}
