// The installation's regional settings as the formatting layer uses them
// (lib/format, lib/plotTime): which conventions numbers, dates and times
// follow, the time zone times and days are shown in, and the units of
// distances and temperatures.  Set once from GET /api/regional
// (stores/regional); the formatters read `regional()`, so a computed or a
// template that formats re-runs when the settings arrive or change.
//
// The conventions are the region's (`country`): decimal and grouping
// separators, the order and separators of a numeric date, 12 or 24 h.  They
// are taken from the region's own language ("de-DE" for Germany, "de-CH" for
// Switzerland, "en-GB" for the UK), because the UI's language combined with
// the region ("en-DE") has English conventions in several regions and none
// at all in others ("en-LU" is US English).  Names (weekdays, months, "AM")
// stay in the UI's language.  Without a region the UI keeps its own fixed
// conventions: a decimal point without grouping, "28.11.2026" and 24 h.
import { shallowRef } from 'vue'

export type DistanceUnit = 'km' | 'mi'
export type TemperatureUnit = '°C' | '°F'

/** The settings as GET /api/regional sends them (each `{ value }`). */
export interface RegionalValues {
  time_zone?: string | null
  distance_unit?: string | null
  temperature_unit?: string | null
  language?: string | null
  country?: string | null
}

/** One piece of a numeric date: day, month, year or the text between them. */
export type DatePart = { k: 'd' | 'm' | 'y' } | { k: 'lit', v: string }

export interface Conventions {
  /** The locale the conventions come from; null: the UI's fixed ones. */
  locale: string | null
  /** The locale numbers are formatted in, and whether they are grouped. */
  numberLocale: string
  grouping: boolean
  decimal: string
  group: string
  /** "28.11.2026" / "28/11/2026" / "11/28/2026" as parts. */
  date: DatePart[]
  /** The same without the year: "28.11." / "28/11" / "11/28". */
  dayMonth: DatePart[]
  hour12: boolean
  /** Between hours and minutes: ":" (Finnish and Danish ".") */
  timeSep: string
}

export interface Regional {
  conventions: Conventions
  /** The time zone times and days are shown in (an IANA name). */
  zone: string
  distance: DistanceUnit
  temperature: TemperatureUnit
}

const lit = (v: string): DatePart => ({ k: 'lit', v })

/** The UI's own conventions (no region set, or before the settings loaded). */
export const FIXED: Conventions = {
  locale: null,
  numberLocale: 'en-US',
  grouping: false,
  decimal: '.',
  group: ',',
  date: [{ k: 'd' }, lit('.'), { k: 'm' }, lit('.'), { k: 'y' }],
  dayMonth: [{ k: 'd' }, lit('.'), { k: 'm' }, lit('.')],
  hour12: false,
  timeSep: ':',
}

/** The browser's time zone: the zone until the installation's is known. */
export function browserZone(): string {
  return new Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
}

/** The locale whose conventions a *country* follows ("DE" → "de-DE"), null
 *  when the browser does not know one for it. */
export function conventionsLocale(country: string | null | undefined, language = 'en'): string | null {
  if (!country || !/^[A-Za-z]{2}$/.test(country)) return null
  const region = country.toUpperCase()
  let own: string | null = null
  try {
    own = new Intl.Locale(`und-${region}`).maximize().language
  } catch { /* no likely language */ }
  for (const lang of [own, language.split(/[-_]/)[0].toLowerCase()]) {
    if (!lang || lang === 'und') continue
    const tag = `${lang}-${region}`
    // A locale the browser lacks silently falls back to another region's.
    const got = new Intl.NumberFormat(tag).resolvedOptions().locale
    if (got === tag) return tag
  }
  return null
}

const HAS_LETTER = /\p{L}/u
const REF = new Date(Date.UTC(2026, 10, 28, 17, 5))   // day 28 > 12: day and month tell apart

function dateParts(locale: string, withYear: boolean): DatePart[] {
  const opts: Intl.DateTimeFormatOptions = withYear
    ? { day: '2-digit', month: '2-digit', year: 'numeric', timeZone: 'UTC' }
    : { day: '2-digit', month: '2-digit', timeZone: 'UTC' }
  const out: DatePart[] = []
  for (const p of new Intl.DateTimeFormat(locale, opts).formatToParts(REF)) {
    if (p.type === 'day') out.push({ k: 'd' })
    else if (p.type === 'month') out.push({ k: 'm' })
    else if (p.type === 'year') out.push({ k: 'y' })
    else if (p.type === 'literal' && !HAS_LETTER.test(p.value)) out.push(lit(p.value))
  }
  // A word dropped from the end ("2026 г.") leaves its space behind.
  const last = out.at(-1)
  if (last?.k === 'lit') {
    const v = last.v.trimEnd()
    if (v) out[out.length - 1] = lit(v)
    else out.pop()
  }
  return out
}

const conventionsCache = new Map<string, Conventions>()

/** The conventions of *locale* (FIXED for null). */
export function conventionsOf(locale: string | null): Conventions {
  if (!locale) return FIXED
  let c = conventionsCache.get(locale)
  if (c) return c
  const num = new Intl.NumberFormat(locale).formatToParts(12345.6)
  const time = new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' })
  const cycle = time.resolvedOptions().hourCycle
  const parts = time.formatToParts(REF)
  const hourAt = parts.findIndex(p => p.type === 'hour')
  const sep = parts[hourAt + 1]?.type === 'literal' ? parts[hourAt + 1].value : ':'
  c = {
    locale,
    numberLocale: locale,
    grouping: true,
    decimal: num.find(p => p.type === 'decimal')?.value ?? '.',
    group: num.find(p => p.type === 'group')?.value ?? ',',
    date: dateParts(locale, true),
    dayMonth: dateParts(locale, false),
    hour12: cycle === 'h11' || cycle === 'h12',
    timeSep: sep.trim() || ':',
  }
  conventionsCache.set(locale, c)
  return c
}

function zoneOk(zone: string | null | undefined): zone is string {
  if (!zone) return false
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: zone })
    return true
  } catch {
    return false
  }
}

/** The settings the layer uses for *values* (GET /api/regional). */
export function regionalOf(values: RegionalValues | null | undefined): Regional {
  const v = values ?? {}
  return {
    conventions: conventionsOf(conventionsLocale(v.country, v.language ?? 'en')),
    zone: zoneOk(v.time_zone) ? v.time_zone : browserZone(),
    distance: v.distance_unit === 'mi' ? 'mi' : 'km',
    temperature: v.temperature_unit === '°F' ? '°F' : '°C',
  }
}

const state = shallowRef<Regional>(regionalOf(null))

/** The settings in use.  Reading them makes a computed or render depend on them. */
export function regional(): Regional {
  return state.value
}

/** Use *values* from now on (null: back to the UI's own conventions). */
export function setRegional(values: RegionalValues | null | undefined): void {
  const next = regionalOf(values)
  const now = state.value
  if (next.conventions === now.conventions && next.zone === now.zone
      && next.distance === now.distance && next.temperature === now.temperature) return
  state.value = next
}

// ── Time zone arithmetic ────────────────────────────────────────────────────

/** A moment as the clock and calendar of the zone show it. */
export interface Wall {
  y: number
  /** 1–12 */
  m: number
  d: number
  h: number
  min: number
  s: number
  /** 0 = Sunday */
  wd: number
}

const zoneFormats = new Map<string, Intl.DateTimeFormat>()
const offsets = new Map<string, number>()
const QUARTER = 900_000   // offsets change on a quarter hour at the earliest

function zoneFormat(zone: string): Intl.DateTimeFormat {
  let f = zoneFormats.get(zone)
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', {
      timeZone: zone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric',
      hour: 'numeric', minute: 'numeric', second: 'numeric',
    })
    zoneFormats.set(zone, f)
  }
  return f
}

/** How far the zone's clock is ahead of UTC at *ms* (ms). */
export function zoneOffset(ms: number, zone = state.value.zone): number {
  if (!Number.isFinite(ms)) return 0   // an invalid date stays invalid, as with Date's own getters
  const bucket = Math.floor(ms / QUARTER) * QUARTER
  const key = `${zone}|${bucket}`
  let off = offsets.get(key)
  if (off === undefined) {
    const p: Record<string, number> = {}
    for (const part of zoneFormat(zone).formatToParts(bucket)) {
      if (part.type !== 'literal') p[part.type] = Number(part.value)
    }
    off = Date.UTC(p.year, p.month - 1, p.day, p.hour % 24, p.minute, p.second) - bucket
    if (offsets.size > 20_000) offsets.clear()
    offsets.set(key, off)
  }
  return off
}

export type Moment = Date | string | number

/** The clock and calendar of the zone at *at*. */
export function wallOf(at: Moment, zone = state.value.zone): Wall {
  const ms = new Date(at).getTime()
  const w = new Date(ms + zoneOffset(ms, zone))
  return { y: w.getUTCFullYear(), m: w.getUTCMonth() + 1, d: w.getUTCDate(), h: w.getUTCHours(),
           min: w.getUTCMinutes(), s: w.getUTCSeconds(), wd: w.getUTCDay() }
}

/** The moment the zone's clock shows *y*-*m*-*d* *h*:*min* (fields may
 *  overflow: day 32 is the 1st of the next month).  A time skipped by a
 *  change to summer time gives the moment after the gap. */
export function fromWall(y: number, m: number, d: number, h = 0, min = 0, zone = state.value.zone): Date {
  const naive = Date.UTC(y, m - 1, d, h, min)
  const first = naive - zoneOffset(naive, zone)
  const second = naive - zoneOffset(first, zone)
  return new Date(first === second ? first : Math.max(first, second))
}

/** The start of the zone's day that *at* is in. */
export function startOfDay(at: Moment, zone = state.value.zone): Date {
  const w = wallOf(at, zone)
  return fromWall(w.y, w.m, w.d, 0, 0, zone)
}

/** The start of the day *days* after the one *at* is in. */
export function addDays(at: Moment, days: number, zone = state.value.zone): Date {
  const w = wallOf(at, zone)
  return fromWall(w.y, w.m, w.d + days, 0, 0, zone)
}

const p2 = (n: number) => String(n).padStart(2, '0')

/** The zone's calendar day of *at*: "2026-11-28". */
export function dayKey(at: Moment, zone = state.value.zone): string {
  const w = wallOf(at, zone)
  return `${w.y}-${p2(w.m)}-${p2(w.d)}`
}

/** A calendar day ("2026-11-28") as the start of that day in the zone. */
export function dayStart(day: string, zone = state.value.zone): Date {
  const [y, m, d] = day.split('-').map(Number)
  return fromWall(y, m, d, 0, 0, zone)
}

/** The weekday of a calendar day ("2026-11-28" → 6), 0 = Sunday. */
export function weekdayOfDay(day: string): number {
  const [y, m, d] = day.split('-').map(Number)
  return new Date(Date.UTC(y, m - 1, d)).getUTCDay()
}

/** The zone's wall clock as "2026-11-28 18:14:05" (*seconds* false: ":00"). */
export function wallString(at: Moment, seconds = false, zone = state.value.zone): string {
  const w = wallOf(at, zone)
  return `${w.y}-${p2(w.m)}-${p2(w.d)} ${p2(w.h)}:${p2(w.min)}:${seconds ? p2(w.s) : '00'}`
}
