// The formatting layer for the charts (with lib/format).  Plotly shows date
// strings as they are, without time zones, and formats with d3 patterns, not
// with the browser's Intl API.  So the charts get from here:
// - timestamps as wall-clock strings of the installation's time zone (plotTime);
// - the d3 date and time patterns of the region's conventions (plotFormat,
//   hoverX, dayTickStops), built from the same conventions as lib/format;
// - the decimal and thousands separators and the names (plotlyLocale), which
//   PlotlyChart applies to every chart, so number formats in hover templates
//   ("%{y:.1f}") and axes follow the region too.
import type { Conventions, DatePart, Moment } from './regional'
import { dayStart, regional, startOfDay, wallString } from './regional'
import { i18n, t } from '../i18n'
import { weekdayName } from './format'

/** A timestamp → "2026-07-03 14:30:00" in the installation's zone. */
export function plotTime(at: Moment): string {
  return wallString(at)
}

/** A timestamp → "2026-07-03 14:00:00": the start of its hour (hourly points). */
export function plotHour(at: Moment): string {
  return `${wallString(at).slice(0, 13)}:00:00`
}

/** The start of today in the installation's zone. */
export function startOfToday(now: Moment = new Date()): Date {
  return startOfDay(now)
}

/** A calendar day ("2026-07-03") as the start of that day in the installation's zone. */
export function localDay(day: string): Date {
  return dayStart(day)
}

/** A chart's wall-clock string ("2026-07-03 14:30:00") back as a calendar day. */
export const plotDay = (x: string): string => x.slice(0, 10)

// ── d3 patterns ─────────────────────────────────────────────────────────────

const esc = (s: string) => s.replace(/%/g, '%%')

function d3Date(parts: DatePart[], shortYear = false): string {
  return parts.map(p => (p.k === 'd' ? '%d' : p.k === 'm' ? '%m' : p.k === 'y' ? (shortYear ? '%y' : '%Y') : p.k === 'lit' ? esc(p.v) : '')).join('')
}

function d3Time(c: Conventions): string {
  return c.hour12 ? `%-I${esc(c.timeSep)}%M %p` : `%H${esc(c.timeSep)}%M`
}

/** What a chart shows of a date:
 *  `hour` "18" / "6 PM", `time` "18:14", `date` "28.11.", `dateYear`
 *  "28.11.2026", `dateShortYear` "28.11.26", `weekday` "Sat", `dayDate`
 *  "Sat 28.11.", `dayDateYear` "Sat 28.11.2026", `dayTime` "Sat 18:14",
 *  `dateTime` "28.11. 18:14", `dayDateTime` "Sat 28.11. 18:14", `monthYear`
 *  "Nov 2026"; the `…Over…` forms are two lines for axis ticks. */
export type PlotFormat =
  | 'hour' | 'time' | 'date' | 'dateYear' | 'dateShortYear' | 'weekday' | 'dayDate' | 'dayDateYear'
  | 'dayTime' | 'dateTime' | 'dayDateTime' | 'monthYear'
  | 'timeOverDay' | 'timeOverDayDate' | 'dayOverDate' | 'monthOverYear'

/** The d3 pattern of *what* in the installation's conventions. */
export function plotFormat(what: PlotFormat): string {
  const c = regional().conventions
  const time = d3Time(c)
  const date = d3Date(c.dayMonth)
  switch (what) {
    case 'hour': return c.hour12 ? '%-I %p' : '%H'
    case 'time': return time
    case 'date': return date
    case 'dateYear': return d3Date(c.date)
    case 'dateShortYear': return d3Date(c.date, true)
    case 'weekday': return '%a'
    case 'dayDate': return `%a ${date}`
    case 'dayDateYear': return `%a ${d3Date(c.date)}`
    case 'dayTime': return `%a ${time}`
    case 'dateTime': return `${date} ${time}`
    case 'dayDateTime': return `%a ${date} ${time}`
    case 'monthYear': return '%b %Y'
    case 'timeOverDay': return `${time}<br>%a`
    case 'timeOverDayDate': return `${time}<br>%a ${date}`
    case 'dayOverDate': return `%a<br>${date}`
    case 'monthOverYear': return '%b<br>%Y'
  }
}

/** The x value of a hover template as *what*: "%{x|%a %d.%m.}". */
export function hoverX(what: PlotFormat, field = 'x'): string {
  return `%{${field}|${plotFormat(what)}}`
}

const DAY_MS = 86_400_000

/** Axis ticks of a chart over hours to weeks: the time and day while a tick
 *  is less than a day apart, else the day. */
export function dayTickStops(): { dtickrange: [number | string | null, number | string | null], value: string }[] {
  return [
    { dtickrange: [null, DAY_MS - 1], value: plotFormat('timeOverDayDate') },
    { dtickrange: [DAY_MS, null], value: plotFormat('dayOverDate') },
  ]
}

/** Ticks for a date axis that sets none of its own (Plotly's automatic ones
 *  are US dates and 24 h). */
export function autoTickStops(): { dtickrange: [number | string | null, number | string | null], value: string }[] {
  return [
    { dtickrange: [null, DAY_MS - 1], value: plotFormat('time') },
    { dtickrange: [DAY_MS, 'M1'], value: plotFormat('dayDate') },
    { dtickrange: ['M1', 'M12'], value: plotFormat('monthYear') },
    { dtickrange: ['M12', null], value: '%Y' },
  ]
}

// ── Plotly's locale ─────────────────────────────────────────────────────────

/** Plotly's `separators` layout setting: the decimal, then the thousands separator. */
export function plotSeparators(): string {
  const c = regional().conventions
  return `${c.decimal}${c.group}`
}

const WEEK = [0, 1, 2, 3, 4, 5, 6]

/** The month names of the UI's language, January first. */
function monthNames(): { long: string[], short: string[] } {
  return {
    long: [
      t('common.month.jan'), t('common.month.feb'), t('common.month.mar'), t('common.month.apr'),
      t('common.month.may'), t('common.month.jun'), t('common.month.jul'), t('common.month.aug'),
      t('common.month.sep'), t('common.month.oct'), t('common.month.nov'), t('common.month.dec'),
    ],
    short: [
      t('common.monthShort.jan'), t('common.monthShort.feb'), t('common.monthShort.mar'), t('common.monthShort.apr'),
      t('common.monthShort.may'), t('common.monthShort.jun'), t('common.monthShort.jul'), t('common.monthShort.aug'),
      t('common.monthShort.sep'), t('common.monthShort.oct'), t('common.monthShort.nov'), t('common.monthShort.dec'),
    ],
  }
}

/** A Plotly locale module with the region's separators and date patterns
 *  and the names of the UI's language (the catalogue); its name changes
 *  with them. */
export function plotlyLocale(): { moduleType: 'locale', name: string, dictionary: Record<string, string>, format: Record<string, unknown> } {
  const c = regional().conventions
  const dayFirst = c.date[0]?.k === 'd'
  return {
    moduleType: 'locale',
    name: `nw-${c.locale ?? 'fixed'}-${i18n.global.locale.value}`.toLowerCase(),
    dictionary: {},
    format: {
      days: WEEK.map(wd => weekdayName(wd, true)),
      shortDays: WEEK.map(wd => weekdayName(wd, false)),
      months: monthNames().long,
      shortMonths: monthNames().short,
      periods: ['AM', 'PM'],
      dateTime: `%a ${d3Date(c.date)} ${d3Time(c)}`,
      date: d3Date(c.date),
      time: d3Time(c),
      decimal: c.decimal,
      thousands: c.group,
      grouping: [3],
      currency: ['', ' €'],
      year: '%Y',
      month: '%b %Y',
      dayMonth: dayFirst ? '%-d %b' : '%b %-d',
      dayMonthYear: dayFirst ? '%-d %b %Y' : '%b %-d, %Y',
    },
  }
}
