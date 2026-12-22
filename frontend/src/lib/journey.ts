// A car's planned journey (core/journeys.Journey.to_dict, with the server's
// day_source and reach): the lines that explain its charge target.
import { fmt, fmtConsumption, fmtDistance, fmtHhmm, fmtHoursShort, fmtUpTo, toShown } from './format'
import { t } from '../i18n'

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
    ? t('cars.journey.distanceRoundTrip', { distance: km(j.distance_km), total: km(j.distance_km * 2) })
    : t('cars.journey.distanceOneWay', { distance: km(j.distance_km) })
}

const DISTANCE_FROM: Record<string, () => string> = {
  title: () => t('cars.journey.fromTitle'), entered: () => t('cars.journey.entered'),
}
const CONSUMPTION_FROM: Record<string, (j: Journey) => string> = {
  recent: j => t('cars.journey.consumptionRecent', { n: fmt(j.consumption.days) }, j.consumption.days),
  learned: () => t('cars.journey.consumptionLearned'),
  setting: () => t('cars.journey.consumptionSetting'),
}
const DEPARTURE_FROM: Record<string, () => string> = {
  event: () => t('cars.journey.departureEvent'), entered: () => t('cars.journey.entered'),
  weekly: () => t('cars.journey.departureWeekly'), learned: () => t('cars.journey.departureLearned'),
  setting: () => t('cars.journey.departureSetting'),
}

export interface JourneyLine { label: string, value: string, note?: string }

/** The breakdown of a journey's target, line by line. */
export function journeyLines(j: Journey): JourneyLine[] {
  const lines: JourneyLine[] = []
  const dist = distanceText(j)
  lines.push({
    label: t('cars.journey.lineDistance'),
    value: dist ?? t('cars.journey.missing'),
    note: j.distance_source ? DISTANCE_FROM[j.distance_source]?.() ?? j.distance_source : undefined,
  })
  lines.push({
    label: t('cars.journey.lineConsumption'),
    value: fmtConsumption(j.consumption.kwh_per_100km),
    note: (CONSUMPTION_FROM[j.consumption.source] ?? (() => j.consumption.source))(j),
  })
  if (j.need_kwh != null) lines.push({ label: t('cars.journey.lineEnergy'), value: `${fmt(Math.round(j.need_kwh))} kWh` })
  lines.push({ label: t('cars.journey.lineReserve'), value: pct(j.reserve_soc_pct) })
  if (j.target_soc_pct != null) {
    lines.push({
      label: t('cars.journey.lineTarget'),
      value: pct(j.target_soc_pct),
      note: j.capped && j.need_soc_pct != null
        ? t('cars.journey.capped', { pct: pct(j.need_soc_pct) })
        : j.target_soc_pct > j.charge_limit_soc_pct
          ? t('cars.journey.aboveLimit', { pct: pct(j.charge_limit_soc_pct) })
          : undefined,
    })
  }
  lines.push({
    label: t('cars.journey.lineDeparture'),
    value: fmtHhmm(j.departure_hhmm),
    note: DEPARTURE_FROM[j.departure_source]?.() ?? j.departure_source,
  })
  return lines
}

/** Whether the target can be reached by the departure, in words. */
export function reachText(j: Journey): string | null {
  const r = j.reach
  if (!r || j.target_soc_pct == null) return null
  if (r.kwh <= 0) return t('cars.journey.reached', { pct: pct(r.soc_pct) })
  const need = {
    kwh: fmt(Math.round(r.kwh)), pct: pct(r.soc_pct), hours: hours(r.hours_needed),
    power: fmtUpTo(r.max_charge_kw, 2), left: hours(r.hours_left),
  }
  return r.reachable ? t('cars.journey.reachable', need) : t('cars.journey.notReachable', need)
}

/** What decides the day when it is not the journey (a day override). */
export function dayNote(j: Journey): string | null {
  if (j.day_source === 'override') return t('cars.journey.dayOverride')
  if (j.day_source === 'skip') return t('cars.journey.daySkipped')
  return null
}
