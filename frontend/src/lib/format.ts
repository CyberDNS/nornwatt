// The formatting layer: every number, date, time, duration and unit the UI
// shows or takes in goes through here (and lib/plotTime for the charts).  It
// follows the installation's regional settings (lib/regional): the region's
// separators and date order, 12 or 24 h, the installation's time zone, and
// km or miles, °C or °F.  Components never format on their own; a test
// (formatGuard.test.ts) keeps it that way.
//
// Values inside the application stay as the API sends them: km, °C, UTC.
// Only what is shown and what is typed in is converted.
import type { Conventions, DatePart, Moment, Wall } from './regional'
import { fromWall, regional, wallOf, wallString } from './regional'
import { t } from '../i18n'

export { dayKey, dayStart, startOfDay, addDays, weekdayOfDay } from './regional'

const DASH = '—'
/** The minus sign of hand-written signed values ("−0.54 €", "−1.2 kWh"). */
const MINUS = '−'

// ── Numbers ─────────────────────────────────────────────────────────────────

const numberFormats = new Map<string, Intl.NumberFormat>()

function numberFormat(c: Conventions, min: number, max: number, grouping = c.grouping): Intl.NumberFormat {
  const key = `${c.numberLocale}|${min}|${max}|${grouping}`
  let f = numberFormats.get(key)
  if (!f) {
    f = new Intl.NumberFormat(c.numberLocale, {
      minimumFractionDigits: min, maximumFractionDigits: max, useGrouping: grouping,
    })
    numberFormats.set(key, f)
  }
  return f
}

/** *v* with *decimals* digits after the separator, in the locale's format:
 *  "1234.5" → "1.234,5" (German), "1,234.5" (UK).  Null is a dash. */
export function fmt(v: number | null | undefined, decimals = 0): string {
  if (v == null || Number.isNaN(Number(v))) return DASH
  // -0.04 at one decimal is "0.0", not "-0.0".
  const n = Number(v)
  const f = numberFormat(regional().conventions, decimals, decimals)
  const s = f.format(n)
  return Math.abs(n) < 0.5 * 10 ** -decimals ? f.format(0) : s
}

/** At most *decimals* digits, trailing zeros left out: 2.5 → "2.5", 3 → "3". */
export function fmtUpTo(v: number | null | undefined, decimals = 2): string {
  if (v == null || Number.isNaN(Number(v))) return DASH
  const n = Number(v)
  const f = numberFormat(regional().conventions, 0, decimals)
  return Math.abs(n) < 0.5 * 10 ** -decimals ? f.format(0) : f.format(n)
}

/** A difference with its sign: "+1.5", "−0.3", "0.0". */
export function fmtSigned(v: number | null | undefined, decimals = 0): string {
  if (v == null || Number.isNaN(Number(v))) return DASH
  const body = fmt(Math.abs(v), decimals)
  const zero = Math.abs(v) < 0.5 * 10 ** -decimals
  return zero ? body : `${v > 0 ? '+' : MINUS}${body}`
}

/** The magnitude of *v* with a "−" before a negative one (no "+"). */
export function fmtMinus(v: number | null | undefined, decimals = 0): string {
  if (v == null || Number.isNaN(Number(v))) return DASH
  const zero = Math.abs(v) < 0.5 * 10 ** -decimals
  return `${v < 0 && !zero ? MINUS : ''}${fmt(Math.abs(v), decimals)}`
}

/** 850 → "850 W", 2310 → "2.31 kW". */
export function fmtPower(w: number | null | undefined): string {
  if (w == null) return DASH
  const abs = Math.abs(w)
  return abs >= 1000 ? `${fmt(w / 1000, 2)} kW` : `${fmt(Math.round(w))} W`
}

interface Drawing {
  power_w?: number | null
  is_virtual?: boolean
  forecast_power_w?: number | null
  learning?: boolean
}

/** The same in words; a forecast is marked ("≈ 380 W"). */
export function fmtDevicePower(d: Drawing): string {
  if (d.learning) return t('devices.badge.learning')
  return d.is_virtual && d.forecast_power_w != null ? t('common.approx', { value: fmtPower(d.forecast_power_w) }) : fmtPower(d.power_w)
}

/** A share as a percentage: 0.934 → "93.4 %". */
export function fmtPct(fraction: number | null | undefined, decimals = 1): string {
  return fraction == null ? DASH : `${fmt(fraction * 100, decimals)} %`
}

/** A power in kW: 4 → "4.0 kW". */
export function fmtKw(kw: number | null | undefined, decimals = 1): string {
  return kw == null ? DASH : `${fmt(kw, decimals)} kW`
}

/** An amount of energy: "0.84 kWh", "12.4 kWh", "153 kWh". */
export function fmtKwh(kwh: number | null | undefined): string {
  if (kwh == null) return DASH
  const abs = Math.abs(kwh)
  return `${fmt(kwh, abs < 10 ? 2 : abs < 100 ? 1 : 0)} kWh`
}

/** "1.2 MB", "830 kB", "512 B". */
export function fmtSize(bytes: number): string {
  if (bytes < 1000) return `${fmt(bytes)} B`
  if (bytes < 1_000_000) return `${fmt(Math.round(bytes / 1000))} kB`
  return `${fmt(bytes / 1_000_000, 1)} MB`
}

/** A currency's narrow symbol ("€", "kr") and its decimals (2; 0 for HUF) as
 *  the browser knows them; null when *code* is not a currency (lib/money). */
export function currencyInfo(code: string): { symbol: string, decimals: number } | null {
  try {
    const f = new Intl.NumberFormat('en', { style: 'currency', currency: code, currencyDisplay: 'narrowSymbol' })
    const symbol = f.formatToParts(1).find(p => p.type === 'currency')?.value ?? code
    return { symbol, decimals: f.resolvedOptions().maximumFractionDigits ?? 2 }
  } catch {
    return null
  }
}

// ── Durations and relative times ────────────────────────────────────────────

/** Seconds since an ISO timestamp as "12s ago" / "3 min ago". */
export function fmtAgo(iso: string | null | undefined, now = Date.now()): string | null {
  if (!iso) return null
  const sec = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000))
  return sec < 90 ? t('common.ago.seconds', { n: fmt(sec) }, sec) : t('common.ago.minutes', { n: fmt(Math.round(sec / 60)) }, Math.round(sec / 60))
}

/** How long something lasted: "45 s", "12 min", "3 h 20 min", "2 d 4 h". */
export function fmtDuration(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000))
  if (s < 60) return t('common.duration.seconds', { n: fmt(s) }, s)
  const min = Math.round(s / 60)
  if (min < 60) return t('common.duration.minutes', { n: fmt(min) }, min)
  if (min < 24 * 60) {
    return min % 60
      ? t('common.duration.hoursMinutes', { h: fmt(Math.floor(min / 60)), min: fmt(min % 60) })
      : t('common.duration.hours', { n: fmt(min / 60) }, min / 60)
  }
  const h = Math.round(min / 60)
  return h % 24
    ? t('common.duration.daysHours', { d: fmt(Math.floor(h / 24)), h: fmt(h % 24) })
    : t('common.duration.days', { n: fmt(h / 24) }, h / 24)
}

/** Hours as "45 min" below one hour, else "1.5 h". */
export function fmtHoursShort(h: number): string {
  return h < 1 ? t('common.duration.minutes', { n: fmt(Math.round(h * 60)) }, Math.round(h * 60)) : t('common.duration.hours', { n: fmt(h, 1) }, h)
}

// ── Units ───────────────────────────────────────────────────────────────────

/** What a value is, for the unit it is shown and typed in:
 *  `distance` (km inside), `temperature` (°C inside), `temperatureDelta`
 *  (a difference in K inside), `consumption` (per 100 km inside). */
export type Quantity = 'distance' | 'temperature' | 'temperatureDelta' | 'consumption'

const KM_PER_MILE = 1.609344

/** The unit *q* is shown in: "km"/"mi", "°C"/"°F", "kWh/100 km"/"kWh/100 mi". */
export function unitOf(q: Quantity): string {
  const r = regional()
  switch (q) {
    case 'distance': return r.distance
    case 'consumption': return `kWh/100 ${r.distance}`
    default: return r.temperature
  }
}

/** The distance unit in use ("km" or "mi"). */
export const distanceUnit = (): string => regional().distance
/** The temperature unit in use ("°C" or "°F"). */
export const temperatureUnit = (): string => regional().temperature

/** An internal value (km, °C, K, kWh/100 km) in the unit it is shown in. */
export function toShown(q: Quantity, v: number): number
export function toShown(q: Quantity, v: number | null | undefined): number | null
export function toShown(q: Quantity, v: number | null | undefined): number | null {
  if (v == null) return null
  const r = regional()
  switch (q) {
    case 'distance': return r.distance === 'mi' ? v / KM_PER_MILE : v
    case 'consumption': return r.distance === 'mi' ? v * KM_PER_MILE : v
    case 'temperature': return r.temperature === '°F' ? v * 9 / 5 + 32 : v
    case 'temperatureDelta': return r.temperature === '°F' ? v * 9 / 5 : v
  }
}

/** A value typed in the shown unit, back in the internal one. */
export function fromShown(q: Quantity, v: number): number
export function fromShown(q: Quantity, v: number | null | undefined): number | null
export function fromShown(q: Quantity, v: number | null | undefined): number | null {
  if (v == null) return null
  const r = regional()
  switch (q) {
    case 'distance': return r.distance === 'mi' ? v * KM_PER_MILE : v
    case 'consumption': return r.distance === 'mi' ? v / KM_PER_MILE : v
    case 'temperature': return r.temperature === '°F' ? (v - 32) * 5 / 9 : v
    case 'temperatureDelta': return r.temperature === '°F' ? v * 5 / 9 : v
  }
}

/** The quantity a unit written by the server stands for (null: shown as it is). */
export function quantityOfUnit(unit: string | null | undefined): Quantity | null {
  const u = (unit ?? '').trim()
  if (u === '°C') return 'temperature'
  if (u === 'K' || u === '°C/h') return 'temperatureDelta'
  if (u === 'km') return 'distance'
  if (u === 'kWh/100 km') return 'consumption'
  return null
}

/** The unit a server-written *unit* is shown in ("°C" → "°F" on an imperial installation). */
export function shownUnit(unit: string | null | undefined): string {
  const u = (unit ?? '').trim()
  if (u === '°C/h') return `${temperatureUnit()}/h`
  const q = quantityOfUnit(u)
  return q && u !== 'K' ? unitOf(q) : unit ?? ''
}

/** A value in a server-written *unit*, converted to the shown one. */
export function toShownIn(unit: string | null | undefined, v: number | null | undefined): number | null {
  const q = quantityOfUnit(unit)
  return v == null ? null : q ? toShown(q, v) : v
}

/** A difference of two values in a server-written *unit*, converted to the
 *  shown unit (a temperature difference scales, it does not shift). */
export function toShownDiff(unit: string | null | undefined, v: number): number {
  const q = quantityOfUnit(unit)
  return q === 'temperature' || q === 'temperatureDelta' ? toShown('temperatureDelta', v) : q ? toShown(q, v) : v
}

/** A distance: "380 km" / "236 mi". */
export function fmtDistance(km: number | null | undefined, decimals = 0): string {
  return km == null ? DASH : `${fmt(toShown('distance', km), decimals)} ${distanceUnit()}`
}

/** A temperature: "18.6 °C" / "65.5 °F". */
export function fmtTemp(c: number | null | undefined, decimals = 1): string {
  return c == null ? DASH : `${fmt(toShown('temperature', c), decimals)} ${temperatureUnit()}`
}

/** A consumption per distance: "18.5 kWh/100 km" / "29.8 kWh/100 mi". */
export function fmtConsumption(kwhPer100km: number | null | undefined, decimals = 1): string {
  return kwhPer100km == null ? DASH : `${fmt(toShown('consumption', kwhPer100km), decimals)} ${unitOf('consumption')}`
}

/** A value in a server-written *unit* with that unit, converted where the
 *  installation shows another: (18.6, "°C") → "65.5 °F". */
export function fmtIn(v: number | null | undefined, unit: string | null | undefined, decimals = 1): string {
  if (v == null) return DASH
  const u = shownUnit(unit)
  return `${fmt(toShownIn(unit, v), decimals)}${u ? ` ${u}` : ''}`
}

// ── Input ───────────────────────────────────────────────────────────────────

/** A number for an input field: the locale's decimal separator, no grouping,
 *  at most *decimals* digits ("2,5" in German).  Empty for null. */
export function fmtInput(v: number | null | undefined, decimals = 6, minDecimals = 0): string {
  if (v == null || Number.isNaN(Number(v))) return ''
  return numberFormat(regional().conventions, Math.min(minDecimals, decimals), decimals, false).format(Number(v))
}

/** What was typed into a number field, null when it is not a number.  Both
 *  "2,5" and "2.5" are 2.5; when both separators appear, the last one is the
 *  decimal separator ("1.234,5", "1,234.5"); a separator that appears more
 *  than once groups digits ("1.234.567"); spaces and apostrophes group too. */
export function parseNumber(text: string | null | undefined): number | null {
  let t = (text ?? '').trim().replace(/[\s  '’]/g, '').replace(/^[−–]/, '-')
  if (!t) return null
  const commas = t.split(',').length - 1
  const points = t.split('.').length - 1
  if (commas && points) {
    const dec = t.lastIndexOf(',') > t.lastIndexOf('.') ? ',' : '.'
    const grp = dec === ',' ? '.' : ','
    if (t.split(dec).length - 1 > 1) return null
    t = t.split(grp).join('').replace(dec, '.')
  } else if (commas > 1 || points > 1) {
    t = t.split(commas > 1 ? ',' : '.').join('')
  } else if (commas === 1) {
    t = t.replace(',', '.')
  }
  if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(t)) return null
  return Number(t)
}

// ── Dates and times ─────────────────────────────────────────────────────────

const pad = (n: number) => String(n).padStart(2, '0')

/** The weekday's name, Sunday first (0) as Date.getUTCDay counts. */
export function weekdayName(wd: number, long: boolean): string {
  const short = [
    () => t('common.weekday.sun'), () => t('common.weekday.mon'), () => t('common.weekday.tue'), () => t('common.weekday.wed'),
    () => t('common.weekday.thu'), () => t('common.weekday.fri'), () => t('common.weekday.sat'),
  ]
  const full = [
    () => t('common.weekdayLong.sun'), () => t('common.weekdayLong.mon'), () => t('common.weekdayLong.tue'), () => t('common.weekdayLong.wed'),
    () => t('common.weekdayLong.thu'), () => t('common.weekdayLong.fri'), () => t('common.weekdayLong.sat'),
  ]
  return (long ? full : short)[wd]()
}

function numericDate(w: Wall, parts: DatePart[]): string {
  return parts.map(p => (p.k === 'd' ? pad(w.d) : p.k === 'm' ? pad(w.m) : p.k === 'y' ? String(w.y) : p.k === 'lit' ? p.v : '')).join('')
}

function clock(w: Wall, c: Conventions): string {
  if (!c.hour12) return `${pad(w.h)}${c.timeSep}${pad(w.min)}`
  return `${w.h % 12 || 12}${c.timeSep}${pad(w.min)} ${w.h < 12 ? 'AM' : 'PM'}`
}

/** Clock time in the installation's zone: "18:14" (12 h regions: "6:14 PM"). */
export function fmtTime(at: Moment): string {
  return clock(wallOf(at), regional().conventions)
}

/** A time of day given as hours and minutes ("08:00" in a schedule):
 *  "08:00" / "8:00 AM". */
export function fmtClock(h: number, min = 0): string {
  return clock({ y: 2000, m: 1, d: 1, h, min, s: 0, wd: 6 }, regional().conventions)
}

/** A time of day written "HH:MM" by the server or config, as the region writes it. */
export function fmtHhmm(hhmm: string | null | undefined): string {
  const m = /^(\d{1,2}):(\d{2})/.exec(hhmm ?? '')
  return m ? fmtClock(Number(m[1]), Number(m[2])) : hhmm ?? ''
}

/** Day and month: "28.11." / "28/11" / "11/28". */
export function fmtDate(at: Moment): string {
  return numericDate(wallOf(at), regional().conventions.dayMonth)
}

/** "28.11. 18:14". */
export function fmtDateTime(at: Moment): string {
  return `${fmtDate(at)} ${fmtTime(at)}`
}

/** "28.11.2026" / "28/11/2026". */
export function fmtDateYear(at: Moment): string {
  return numericDate(wallOf(at), regional().conventions.date)
}

/** A full timestamp: "28.11.2026 18:14". */
export function fmtStamp(at: Moment): string {
  return `${fmtDateYear(at)} ${fmtTime(at)}`
}

/** The weekday: "Sat"; *long*: "Saturday". */
export function fmtWeekday(at: Moment, long = false): string {
  return weekdayName(wallOf(at).wd, long)
}

/** A day: "Sat 05.12."; *long*: "Saturday 05.12.". */
export function fmtDayDate(at: Moment, long = false): string {
  return `${fmtWeekday(at, long)} ${fmtDate(at)}`
}

/** The day of the month: "05." where the region writes "05.12.", else "05". */
export function fmtDayOfMonth(at: Moment): string {
  const parts = regional().conventions.dayMonth
  const i = parts.findIndex(p => p.k === 'd')
  const next = parts[i + 1]
  const dot = i === 0 && next?.k === 'lit' && next.v.trim() === '.'
  return `${pad(wallOf(at).d)}${dot ? '.' : ''}`
}

/** A day of the month for a narrow column: "Sat 05.". */
export function fmtWeekdayDay(at: Moment): string {
  return `${fmtWeekday(at)} ${fmtDayOfMonth(at)}`
}

/** A day with its year: "Sat 05.12.2026". */
export function fmtDayDateYear(at: Moment): string {
  return `${fmtWeekday(at)} ${fmtDateYear(at)}`
}

/** Whole days from the day of *now* to the day of *at*, in the installation's zone. */
export function daysFrom(at: Moment, now: Moment = new Date()): number {
  const a = wallOf(at)
  const b = wallOf(now)
  return Math.round((Date.UTC(a.y, a.m - 1, a.d) - Date.UTC(b.y, b.m - 1, b.d)) / 86_400_000)
}

/** A time with its day when that is not today: "18:14", "tomorrow 18:14", "Mon 18:14". */
export function fmtWhen(at: Moment, now: Moment = new Date()): string {
  const days = daysFrom(at, now)
  if (days === 0) return fmtTime(at)
  if (days === 1) return t('common.tomorrowAt', { time: fmtTime(at) })
  if (days === -1) return t('common.yesterdayAt', { time: fmtTime(at) })
  return t('common.weekdayAt', { weekday: fmtWeekday(at), time: fmtTime(at) })
}

/** A day and time for dates further away: "Sat 05.12. 17:28". */
export function fmtDayTime(at: Moment): string {
  return `${fmtWeekday(at)} ${fmtDateTime(at)}`
}

/** A moment for an `<input type="datetime-local">`: the installation's wall
 *  clock, "2026-11-28T18:14". */
export function toWallInput(at: Moment): string {
  return wallString(at).slice(0, 16).replace(' ', 'T')
}

/** What a datetime-local input holds ("2026-11-28T18:14"), as the moment the
 *  installation's clock shows it (an invalid date for anything else). */
export function fromWallInput(text: string | null | undefined): Date {
  const m = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)/.exec(text ?? '')
  return m ? fromWall(+m[1], +m[2], +m[3], +m[4], +m[5]) : new Date(Number.NaN)
}

// ── Text ────────────────────────────────────────────────────────────────────

/** *text* broken at spaces into lines of at most ~*width* characters
 *  (a longer word gets a line of its own) — for chart tooltips. */
export function wrapLines(text: string | null | undefined, width = 60): string[] {
  const lines: string[] = []
  let line = ''
  for (const word of (text ?? '').split(' ').filter(Boolean)) {
    if (line && line.length + 1 + word.length > width) {
      lines.push(line)
      line = word
    } else {
      line = line ? `${line} ${word}` : word
    }
  }
  if (line) lines.push(line)
  return lines
}
