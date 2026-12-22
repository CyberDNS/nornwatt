// What the UI says about a learned model (an entry of /api/learned),
// shared by the Learning overview and the device pages.

import type { LearnedCategory, LearnedEntry, LearnedOnPower, LearnedPrice } from './types'
import { curveSubline } from '../powerCurve'
import { fmt, fmtPct, shownUnit, toShownDiff } from '../format'
import { fmtPricePerKwh } from '../money'

type Entry = LearnedEntry | null | undefined

export interface LearnedKind {
  id: LearnedCategory
  title: string
  about: string
}

export const LEARNED_KINDS: LearnedKind[] = [
  { id: 'consumption', title: 'Consumption forecasts',
    about: 'Daily energy per consumer, from the outdoor temperature and the kind of day, spread over the day with a learned hourly shape. For a device that runs and pauses, such as a heat pump, the next hours follow whether it runs now, from its learned on/off cycle. Feeds the consumption forecast.' },
  { id: 'pv', title: 'Solar forecast',
    about: 'The PV system learned from its measured production against past weather forecasts: orientation, tilt, peak power, shading and snow. Applied to the current weather forecast and corrected by the last hour. Feeds the PV forecast.' },
  { id: 'thermal', title: 'Heating and cooling behaviour',
    about: 'Devices kept between a minimum and a maximum (aquarium, fridge, AC): how fast the value drifts while idle and moves while running. Lets the planner shift their runs.' },
  { id: 'storage', title: 'Battery efficiency',
    about: 'Efficiency and constant self-consumption from the energy balance: the charged and discharged energy against the change of the stored energy over long windows. Tells the planner what shifting and holding energy really costs.' },
  { id: 'habits', title: 'Driving habits',
    about: 'How much energy each car uses per weekday, when it leaves and comes back and how often it is plugged in at night, from its SoC, odometer and charging sessions. Lets the planner follow the car over the next days: every target of the week and the trips in between.' },
  { id: 'power', title: 'Charging and discharging power',
    about: 'How much power each battery and car takes and gives at each SoC: most slow down when nearly full, many batteries also when nearly empty. Learned from the minutes they gave clearly less than Nornwatt asked for. Tells the planner how long a top-off really takes.' },
  { id: 'switched', title: 'Power while on',
    about: 'What a load behind a measuring plug draws while it runs, from the plug\'s own power history: the typical draw while switched on, without the start-up minutes and the time it idles. Replaces the configured power while on in the plan, the savings and the control once enough on-time is measured.' },
  { id: 'price', title: 'Electricity prices',
    about: 'The spot price of the days after the published day-ahead prices, learned from the price history and from the load, wind and solar power that weather forecasts imply. Gives the plan its estimated prices.' },
]

export function learnedKind(item: LearnedEntry): LearnedCategory {
  return item.category ?? (item.kind === 'thermal' ? 'thermal' : item.kind === 'efficiency' ? 'storage'
    : item.kind === 'pv' ? 'pv' : item.kind === 'habits' ? 'habits' : item.kind === 'power_curve' ? 'power'
    : item.kind === 'on_power' ? 'switched' : 'consumption')
}

/** Whether the last plan used the spot price forecast's estimates (its ``plan``
 *  entry): ``used`` null while there is no plan; ``reason`` when it is not used. */
export function pricePlanUse(item: LearnedPrice | null | undefined): { used: boolean | null, text: string, reason: string | null } {
  const p = item?.plan
  if (!p || p.state === 'no_plan') return { used: null, text: 'No plan yet', reason: null }
  if (p.state === 'used') {
    return { used: true, text: p.outlook ? 'Used by the plan, also for its outlook' : 'Used by the plan', reason: null }
  }
  if (p.state === 'weekly_mean' && !item?.has_weather_model) {
    return { used: true, text: 'Used by the plan (the mean of the last week)', reason: null }
  }
  const text = p.state === 'weekly_mean'
    ? 'Not used by the plan: it gets only the mean of the last week'
    : 'Not used by the plan'
  return { used: false, text, reason: p.reason ?? null }
}

/** The status pill: whether planning uses what was learned. */
export function learnedStatus(item: Entry): { cls: string, text: string } {
  const s = item?.status
  if (item?.kind === 'efficiency') {
    if (s === 'learned') return { cls: 'pill-ok', text: 'Learned value in plan' }
    if (s === 'observing') return { cls: 'pill-warn', text: 'Learned, plan uses configured' }
    if (s === 'collecting') return { cls: 'pill-warn', text: `Collecting (${item.balance?.windows ?? 0} windows, ${fmt(item.balance?.days ?? 0, 1)} days)` }
    return { cls: 'pill-off', text: 'Not enough data yet' }
  }
  if (item?.kind === 'habits') {
    if (s === 'learned') return { cls: 'pill-ok', text: 'Used by the plan' }
    if (s === 'observing') return { cls: 'pill-warn', text: 'Learned, not used by the plan' }
    if (s === 'collecting') return { cls: 'pill-warn', text: `Collecting (${item.model?.days ?? 0} of ${item.min_days ?? 14} days)` }
    return { cls: 'pill-off', text: 'Not enough data yet' }
  }
  if (item?.kind === 'power_curve') {
    const car = item.device_kind === 'vehicle'
    if (s === 'learned') return { cls: 'pill-ok', text: 'Learned curve in plan' }
    if (s === 'observing') return { cls: 'pill-warn', text: car ? 'Learned, plan uses the car limit' : 'Learned, plan uses max power' }
    if (s === 'collecting') return { cls: 'pill-warn', text: car ? 'Collecting, nothing learned yet' : 'Collecting, no slowing down seen yet' }
    return { cls: 'pill-off', text: 'Not enough data yet' }
  }
  if (item?.kind === 'on_power') {
    if (s === 'learned') return { cls: 'pill-ok', text: 'Learned value in plan' }
    if (s === 'collecting') return { cls: 'pill-warn', text: `Collecting (${fmtHours(item.on_hours)} of ${item.min_on_hours} h on)` }
    if (s === 'configured') return { cls: 'pill-warn', text: 'Using the configured value' }
    return { cls: 'pill-off', text: 'Power not known yet' }
  }
  if (item?.kind === 'price') {
    if (s === 'fitted' && pricePlanUse(item).used === false) return { cls: 'pill-warn', text: 'Model fitted, not used by the plan' }
    if (s === 'fitted') return { cls: 'pill-ok', text: 'Model active' }
    if (s === 'learning') return { cls: 'pill-warn', text: 'Learning, history is being fetched' }
    if (s === 'weekly_mean') return { cls: 'pill-warn', text: 'Using the mean of the last week' }
    return { cls: 'pill-off', text: 'No prices yet' }
  }
  if (item?.kind === 'thermal') {
    return s === 'learned'
      ? { cls: 'pill-ok', text: 'Learned model active' }
      : { cls: 'pill-warn', text: 'Using configured rates' }
  }
  if (s === 'fitted' && learnedNothing(item)) return { cls: 'pill-off', text: 'No consumption seen' }
  if (s === 'fitted') return { cls: 'pill-ok', text: 'Model active' }
  if (s === 'fallback') return { cls: 'pill-warn', text: 'Using fallback profile' }
  if (s === 'provisional') return { cls: 'pill-warn', text: 'Using what was measured so far' }
  return { cls: 'pill-off', text: 'No model' }
}

/** A consumption model fitted on days without any consumption: it forecasts
 *  zero, which is right for a device that is off but says nothing about it. */
export function learnedNothing(item: Entry): boolean {
  if (!item || item.kind) return false
  const m = item.model
  if (!m) return false
  const level = m.mode === 'temperature'
    ? (m.floor_kwh ?? 0) + Math.abs(m.slope_kwh_per_k ?? 0)
    : Math.max(0, ...Object.values(m.level_kwh ?? {}).map(v => v ?? 0))
  return level < 0.005 && (m.mae_kwh ?? 0) < 0.005
}

/** What a model is, in a few words, next to the device's name. */
export function learnedTitle(item: LearnedEntry): string {
  switch (learnedKind(item)) {
    case 'pv': return 'Solar forecast'
    case 'thermal': return 'Heating and cooling behaviour'
    case 'storage': return 'Efficiency'
    case 'habits': return 'Driving habits'
    case 'power': return 'Power by SoC'
    case 'switched': return 'Power while on'
    case 'price': return 'Spot price forecast'
    default: return 'Consumption forecast'
  }
}

/** Whether the model produces a forecast for the next days (the future part of a device page). */
export function learnedHasForecast(item: LearnedEntry): boolean {
  return learnedKind(item) === 'pv' || learnedKind(item) === 'consumption'
}

const num = (v: number | null | undefined, decimals = 1) => (v == null ? null : fmt(v, decimals))

/** One figure that says how good the model is, for the overview. */
export function learnedHeadline(item: LearnedEntry): string {
  if (item.kind === 'efficiency') {
    const b = item.balance
    return b ? `${fmtPct(b.round_trip, 1)} round trip · ${fmt(Math.round(b.self_consumption_w))} W` : 'no estimate yet'
  }
  if (item.kind === 'habits') {
    const w = item.model?.weekdays
    if (!w) return 'no complete day yet'
    const workdays = [1, 2, 3, 4, 5].map(d => w[String(d)]?.p50_kwh ?? 0)
    const typical = workdays.reduce((a, b) => a + b, 0) / workdays.length
    return `~${fmt(typical, 0)} kWh per workday · ${item.model?.days} days`
  }
  if (item.kind === 'power_curve') {
    if (item.device_kind === 'vehicle') {
      const charge = (item.directions ?? []).find(d => d.direction === 'charge')
      return charge ? curveSubline(charge, 'vehicle') : 'nothing learned yet'
    }
    const slows = (item.directions ?? []).filter(d => d.tapers).map(d => d.direction)
    return slows.length ? `slows down ${slows.join(' and ')}` : 'no slowing down seen'
  }
  if (item.kind === 'on_power') {
    return item.learned_w != null
      ? `${Math.round(item.learned_w)} W while on · ${fmtHours(item.on_hours)} h in ${item.runs} runs`
      : 'nothing measured yet'
  }
  if (item.kind === 'price') {
    // Measured on published days once there is a week of them, else on the days it learned from.
    const measured = (item.accuracy ?? []).find(a => a.lead === 1)
    if (measured && measured.days >= 7) return `±${fmtPricePerKwh(measured.mae / 1000)} one day ahead, measured`
    const trained = (item.model?.leads ?? []).find(l => l.lead === 1)
    return trained ? `±${fmtPricePerKwh(trained.mae / 1000)} one day ahead` : 'no model yet'
  }
  if (item.kind === 'thermal') {
    // What a prediction is off by, not the error of one 15-minute rate
    // (that one is mostly the sensor's resolution).
    const unit = shownUnit(item.unit)
    const err = item.model?.horizon_error
    if (err != null) return `±${fmt(toShownDiff(item.unit, err), 2)} ${unit} ${num(item.model?.horizon_h, 0)} h ahead`
    const rmse = item.model?.rmse
    return rmse == null ? 'no model yet' : `±${fmt(toShownDiff(item.unit, rmse), 3)} ${unit}/h per step`
  }
  const mae = num(item.model?.mae_kwh)
  if (mae == null) return 'no model yet'
  return learnedNothing(item) ? 'always off in the days it learned from' : `±${mae} kWh/day`
}

function fmtHours(h: number | null | undefined): string {
  return fmt(h ?? 0, 1)
}

const watts = (w: number | null | undefined): string => (w == null ? '—' : `${fmt(Math.round(w))} W`)

/** The words for a switch's power while on (an ``on_power`` entry of
 *  /api/learned, or its summary): learned, configured and what the plan uses. */
export function onPowerText(item: Partial<LearnedOnPower> | null | undefined): {
  learned: string, basis: string, configured: string, used: string, usedSub: string, hint: string,
} {
  const runs = item?.runs ?? 0
  const learned = item?.learned_w != null ? watts(item.learned_w) : '—'
  const basis = item?.learned_w != null
    ? `from ${fmtHours(item.on_hours)} h on in ${runs} run${runs === 1 ? '' : 's'}`
      + (item.low_w != null && item.high_w != null && Math.round(item.low_w) !== Math.round(item.high_w)
        ? ` · mostly ${Math.round(item.low_w)}–${Math.round(item.high_w)} W` : '')
    : `nothing measured yet: needs ${item?.min_on_hours ?? 2} h on in ${item?.min_runs ?? 3} runs`
  const configured = item?.configured_w != null ? watts(item.configured_w) : 'not set'
  let used = watts(item?.power_w)
  let usedSub = ''
  if (item?.source === 'learned') usedSub = 'the learned value'
  else if (item?.source === 'configured') {
    usedSub = item?.learned_w != null
      ? `the configured value, until ${item.min_on_hours} h on in ${item.min_runs} runs are measured`
      : 'the configured value'
  } else {
    used = 'Not known yet'
    usedSub = 'not planned until enough on-time is measured; the switch stays as it is released'
  }
  const hint = item?.source === 'learned'
    ? `Learned: ${learned} (${basis}), used instead of this value.`
    : item?.learned_w != null
      ? `Learned so far: ${learned} (${basis}); used once ${item.min_on_hours} h on in ${item.min_runs} runs are measured.`
      : 'Nothing learned yet: the power sensor\'s history is read in the background.'
  return { learned, basis, configured, used, usedSub, hint }
}
