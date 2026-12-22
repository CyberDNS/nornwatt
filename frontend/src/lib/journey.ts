// A car's planned journey (core/journeys.Journey.to_dict, with the server's
// day_source and reach): the lines that explain its charge target.
import { fmt, fmtConsumption, fmtDistance, fmtHhmm, fmtHoursShort, fmtUpTo, toShown } from './format'

export interface Journey {
  date: string
  last: string
  title: string | null
  multi_day: boolean
  complete: boolean
  departure: string
  departure_hhmm: string
  departure_source: string
  back: string
  distance_km: number | null
  distance_source: string | null
  title_distance_km: number | null
  round_trip: boolean
  round_trip_source: string
  covered_km: number | null
  consumption: { kwh_per_100km: number, source: string, days: number }
  need_kwh: number | null
  reserve_soc_pct: number
  need_soc_pct: number | null
  target_soc_pct: number | null
  capped: boolean
  charge_limit_soc_pct: number
  capacity_kwh: number
  entry?: { distance_km: number | null, round_trip: boolean | null, departure: string | null } | null
  day_source?: string
  day_target_soc_pct?: number | null
  reach?: { soc_pct: number, kwh: number, hours_needed: number, hours_left: number,
    max_charge_kw: number, reachable: boolean } | null
}

// A whole distance without decimals, any other with one.
const km = (v: number) => fmtDistance(v, Number.isInteger(Math.round(toShown('distance', v) * 10) / 10) ? 0 : 1)
const pct = (v: number) => `${fmt(Math.round(v))} %`
const hours = fmtHoursShort

/** "380 km, there and back = 760 km" / "380 km, one way". */
export function distanceText(j: Journey): string | null {
  if (j.distance_km == null) return null
  return j.round_trip
    ? `${km(j.distance_km)}, there and back = ${km(j.distance_km * 2)}`
    : `${km(j.distance_km)}, one way`
}

const DISTANCE_FROM: Record<string, string> = { title: 'from the event title', entered: 'entered' }
const CONSUMPTION_FROM: Record<string, (j: Journey) => string> = {
  recent: j => `the car's last ${j.consumption.days} days with an odometer`,
  learned: () => 'learned from all of the car\'s days',
  setting: () => 'the car\'s setting, nothing learned yet',
}
const DEPARTURE_FROM: Record<string, string> = {
  event: 'the event\'s start', entered: 'entered', weekly: 'the weekly target\'s time',
  learned: 'the car\'s usual departure', setting: 'the car\'s setting',
}

export interface JourneyLine { label: string, value: string, note?: string }

/** The breakdown of a journey's target, line by line. */
export function journeyLines(j: Journey): JourneyLine[] {
  const lines: JourneyLine[] = []
  const dist = distanceText(j)
  lines.push({
    label: 'Distance',
    value: dist ?? 'missing',
    note: j.distance_source ? DISTANCE_FROM[j.distance_source] ?? j.distance_source : undefined,
  })
  lines.push({
    label: 'Consumption',
    value: fmtConsumption(j.consumption.kwh_per_100km),
    note: (CONSUMPTION_FROM[j.consumption.source] ?? (() => j.consumption.source))(j),
  })
  if (j.need_kwh != null) lines.push({ label: 'Energy needed', value: `${fmt(Math.round(j.need_kwh))} kWh` })
  lines.push({ label: 'Reserve on return', value: pct(j.reserve_soc_pct) })
  if (j.target_soc_pct != null) {
    lines.push({
      label: 'Target',
      value: pct(j.target_soc_pct),
      note: j.capped && j.need_soc_pct != null
        ? `needs ${pct(j.need_soc_pct)}: charging on the way will be needed`
        : j.target_soc_pct > j.charge_limit_soc_pct
          ? `above the ${pct(j.charge_limit_soc_pct)} charge limit: the rest is charged just before departure`
          : undefined,
    })
  }
  lines.push({
    label: 'Departure',
    value: fmtHhmm(j.departure_hhmm),
    note: DEPARTURE_FROM[j.departure_source] ?? j.departure_source,
  })
  return lines
}

/** Whether the target can be reached by the departure, in words. */
export function reachText(j: Journey): string | null {
  const r = j.reach
  if (!r || j.target_soc_pct == null) return null
  if (r.kwh <= 0) return `Already at ${pct(r.soc_pct)}: the target is reached.`
  const need = `${fmt(Math.round(r.kwh))} kWh from ${pct(r.soc_pct)} take about ${hours(r.hours_needed)} at ${fmtUpTo(r.max_charge_kw, 2)} kW`
  return r.reachable
    ? `Reachable: ${need}, ${hours(r.hours_left)} left.`
    : `Not reachable in time: ${need}, only ${hours(r.hours_left)} left.`
}

/** What decides the day when it is not the journey (a day override). */
export function dayNote(j: Journey): string | null {
  if (j.day_source === 'override') return 'A change for this day comes first: the plan uses it instead.'
  if (j.day_source === 'skip') return 'This day is skipped: the plan has no target for it.'
  return null
}
