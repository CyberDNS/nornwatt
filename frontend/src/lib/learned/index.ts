// What the UI says about a learned model (an entry of /api/learned),
// shared by the Learning overview and the device pages.

import { t } from '../../i18n'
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
  { id: 'consumption', get title() { return t('learning.kinds.consumption.title') }, get about() { return t('learning.kinds.consumption.about') } },
  { id: 'pv', get title() { return t('learning.kinds.pv.title') }, get about() { return t('learning.kinds.pv.about') } },
  { id: 'thermal', get title() { return t('learning.kinds.thermal.title') }, get about() { return t('learning.kinds.thermal.about') } },
  { id: 'storage', get title() { return t('learning.kinds.storage.title') }, get about() { return t('learning.kinds.storage.about') } },
  { id: 'habits', get title() { return t('learning.kinds.habits.title') }, get about() { return t('learning.kinds.habits.about') } },
  { id: 'power', get title() { return t('learning.kinds.power.title') }, get about() { return t('learning.kinds.power.about') } },
  { id: 'switched', get title() { return t('learning.kinds.switched.title') }, get about() { return t('learning.kinds.switched.about') } },
  { id: 'price', get title() { return t('learning.kinds.price.title') }, get about() { return t('learning.kinds.price.about') } },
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
  if (!p || p.state === 'no_plan') return { used: null, text: t('learning.pricePlan.noPlan'), reason: null }
  if (p.state === 'used') {
    return { used: true, text: p.outlook ? t('learning.pricePlan.usedWithOutlook') : t('learning.pricePlan.used'), reason: null }
  }
  if (p.state === 'weekly_mean' && !item?.has_weather_model) {
    return { used: true, text: t('learning.pricePlan.usedWeeklyMean'), reason: null }
  }
  const text = p.state === 'weekly_mean'
    ? t('learning.pricePlan.notUsedWeeklyMean')
    : t('learning.pricePlan.notUsed')
  return { used: false, text, reason: p.reason ?? null }
}

/** The status pill: whether planning uses what was learned. */
export function learnedStatus(item: Entry): { cls: string, text: string } {
  const s = item?.status
  if (item?.kind === 'efficiency') {
    if (s === 'learned') return { cls: 'pill-ok', text: t('learning.status.learnedValueInPlan') }
    if (s === 'observing') return { cls: 'pill-warn', text: t('learning.status.efficiencyObserving') }
    if (s === 'collecting') {
      return { cls: 'pill-warn', text: t('learning.status.efficiencyCollecting', { windows: item.balance?.windows ?? 0, days: fmt(item.balance?.days ?? 0, 1) }) }
    }
    return { cls: 'pill-off', text: t('learning.status.notEnoughData') }
  }
  if (item?.kind === 'habits') {
    if (s === 'learned') return { cls: 'pill-ok', text: t('learning.status.usedByPlan') }
    if (s === 'observing') return { cls: 'pill-warn', text: t('learning.status.habitsObserving') }
    if (s === 'collecting') return { cls: 'pill-warn', text: t('learning.status.habitsCollecting', { days: item.model?.days ?? 0, needed: item.min_days ?? 14 }) }
    return { cls: 'pill-off', text: t('learning.status.notEnoughData') }
  }
  if (item?.kind === 'power_curve') {
    const car = item.device_kind === 'vehicle'
    if (s === 'learned') return { cls: 'pill-ok', text: t('learning.status.curveInPlan') }
    if (s === 'observing') return { cls: 'pill-warn', text: car ? t('learning.status.curveObservingCar') : t('learning.status.curveObserving') }
    if (s === 'collecting') return { cls: 'pill-warn', text: car ? t('learning.status.curveCollectingCar') : t('learning.status.curveCollecting') }
    return { cls: 'pill-off', text: t('learning.status.notEnoughData') }
  }
  if (item?.kind === 'on_power') {
    if (s === 'learned') return { cls: 'pill-ok', text: t('learning.status.learnedValueInPlan') }
    if (s === 'collecting') return { cls: 'pill-warn', text: t('learning.status.onPowerCollecting', { hours: fmtHours(item.on_hours), needed: item.min_on_hours }) }
    if (s === 'configured') return { cls: 'pill-warn', text: t('learning.status.usingConfigured') }
    return { cls: 'pill-off', text: t('learning.status.powerNotKnown') }
  }
  if (item?.kind === 'price') {
    if (s === 'fitted' && pricePlanUse(item).used === false) return { cls: 'pill-warn', text: t('learning.status.priceNotUsed') }
    if (s === 'fitted') return { cls: 'pill-ok', text: t('learning.status.modelActive') }
    if (s === 'learning') return { cls: 'pill-warn', text: t('learning.status.priceLearning') }
    if (s === 'weekly_mean') return { cls: 'pill-warn', text: t('learning.status.weeklyMean') }
    return { cls: 'pill-off', text: t('learning.status.noPrices') }
  }
  if (item?.kind === 'thermal') {
    return s === 'learned'
      ? { cls: 'pill-ok', text: t('learning.status.thermalLearned') }
      : { cls: 'pill-warn', text: t('learning.status.thermalConfigured') }
  }
  if (s === 'fitted' && learnedNothing(item)) return { cls: 'pill-off', text: t('learning.status.noConsumption') }
  if (s === 'fitted') return { cls: 'pill-ok', text: t('learning.status.modelActive') }
  if (s === 'fallback') return { cls: 'pill-warn', text: t('learning.status.fallback') }
  if (s === 'provisional') return { cls: 'pill-warn', text: t('learning.status.provisional') }
  return { cls: 'pill-off', text: t('learning.status.noModel') }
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
    case 'pv': return t('learning.title.pv')
    case 'thermal': return t('learning.title.thermal')
    case 'storage': return t('learning.title.storage')
    case 'habits': return t('learning.title.habits')
    case 'power': return t('learning.title.power')
    case 'switched': return t('learning.title.switched')
    case 'price': return t('learning.title.price')
    default: return t('learning.title.consumption')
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
    return b
      ? t('learning.headline.efficiency', { roundTrip: fmtPct(b.round_trip, 1), selfConsumption: fmt(Math.round(b.self_consumption_w)) })
      : t('learning.headline.noEstimate')
  }
  if (item.kind === 'habits') {
    const w = item.model?.weekdays
    if (!w) return t('learning.headline.noCompleteDay')
    const workdays = [1, 2, 3, 4, 5].map(d => w[String(d)]?.p50_kwh ?? 0)
    const typical = workdays.reduce((a, b) => a + b, 0) / workdays.length
    return t('learning.headline.habits', { kwh: fmt(typical, 0), days: item.model?.days ?? 0 })
  }
  if (item.kind === 'power_curve') {
    if (item.device_kind === 'vehicle') {
      const charge = (item.directions ?? []).find(d => d.direction === 'charge')
      return charge ? curveSubline(charge, 'vehicle') : t('learning.headline.nothingLearned')
    }
    const slows = (item.directions ?? []).filter(d => d.tapers).map(d => d.direction)
    if (slows.length === 2) {
      return slows[0] === 'charge' ? t('learning.headline.slowsChargeAndDischarge') : t('learning.headline.slowsDischargeAndCharge')
    }
    if (slows.length === 1) return slows[0] === 'charge' ? t('learning.headline.slowsCharge') : t('learning.headline.slowsDischarge')
    return t('learning.headline.noSlowing')
  }
  if (item.kind === 'on_power') {
    return item.learned_w != null
      ? t('learning.headline.onPower', { power: Math.round(item.learned_w), hours: fmtHours(item.on_hours), runs: item.runs })
      : t('learning.headline.nothingMeasured')
  }
  if (item.kind === 'price') {
    // Measured on published days once there is a week of them, else on the days it learned from.
    const measured = (item.accuracy ?? []).find(a => a.lead === 1)
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
    if (measured && measured.days >= 7) return `±${fmtPricePerKwh(measured.mae / 1000)} one day ahead, measured`
    const trained = (item.model?.leads ?? []).find(l => l.lead === 1)
    return trained ? `±${fmtPricePerKwh(trained.mae / 1000)} one day ahead` : 'no model yet'
=======
    if (measured && measured.days >= 7) return t('learning.headline.priceMeasured', { error: fmt(measured.mae / 10, 1) })
    const trained = (item.model?.leads ?? []).find(l => l.lead === 1)
    return trained ? t('learning.headline.price', { error: fmt(trained.mae / 10, 1) }) : t('learning.headline.noModel')
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
  }
  if (item.kind === 'thermal') {
    // What a prediction is off by, not the error of one 15-minute rate
    // (that one is mostly the sensor's resolution).
    const unit = shownUnit(item.unit)
    const err = item.model?.horizon_error
    if (err != null) return t('learning.headline.thermalAhead', { error: fmt(toShownDiff(item.unit, err), 2), unit, hours: num(item.model?.horizon_h, 0) ?? '' })
    const rmse = item.model?.rmse
    return rmse == null ? t('learning.headline.noModel') : t('learning.headline.thermalStep', { error: fmt(toShownDiff(item.unit, rmse), 3), unit })
  }
  const mae = num(item.model?.mae_kwh)
  if (mae == null) return t('learning.headline.noModel')
  return learnedNothing(item) ? t('learning.headline.alwaysOff') : t('learning.headline.consumption', { error: mae })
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
    ? (item.low_w != null && item.high_w != null && Math.round(item.low_w) !== Math.round(item.high_w)
        ? t('learning.onPower.basisRange', { hours: fmtHours(item.on_hours), n: runs, low: Math.round(item.low_w), high: Math.round(item.high_w) }, runs)
        : t('learning.onPower.basis', { hours: fmtHours(item.on_hours), n: runs }, runs))
    : t('learning.onPower.nothingYet', { hours: item?.min_on_hours ?? 2, runs: item?.min_runs ?? 3 })
  const configured = item?.configured_w != null ? watts(item.configured_w) : t('learning.onPower.notSet')
  let used = watts(item?.power_w)
  let usedSub = ''
  if (item?.source === 'learned') usedSub = t('learning.onPower.usedLearned')
  else if (item?.source === 'configured') {
    usedSub = item?.learned_w != null
      ? t('learning.onPower.usedConfiguredUntil', { hours: item.min_on_hours ?? 0, runs: item.min_runs ?? 0 })
      : t('learning.onPower.usedConfigured')
  } else {
    used = t('learning.onPower.notKnown')
    usedSub = t('learning.onPower.notPlanned')
  }
  const hint = item?.source === 'learned'
    ? t('learning.onPower.hintLearned', { learned, basis })
    : item?.learned_w != null
      ? t('learning.onPower.hintSoFar', { learned, basis, hours: item.min_on_hours ?? 0, runs: item.min_runs ?? 0 })
      : t('learning.onPower.hintNothing')
  return { learned, basis, configured, used, usedSub, hint }
}
