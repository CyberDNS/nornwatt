// Dates of the Calendar page (views/CalendarView.vue), as local ISO dates
// (YYYY-MM-DD), the form the calendar API uses.
import { dayKey } from './regional'
import { t } from '../i18n'

const DAY_TYPE_SOURCES: Record<string, () => string> = {
  manual: () => t('calendars.source.manual'),
  calendar: () => t('calendars.source.calendar'),
  holiday: () => t('calendars.source.holiday'),
  default: () => t('calendars.source.default'),
  household: () => t('calendars.source.household'),
  people: () => t('calendars.source.people'),
  named: () => t('calendars.source.named'),
}

/** Where a day type came from (core/day_types.SOURCE_LABELS), in words; an
 *  unknown source as it is. */
export function dayTypeSource(source: string | null | undefined): string {
  return DAY_TYPE_SOURCES[source ?? '']?.() ?? source ?? ''
}

/** The installation's calendar day of *d* as YYYY-MM-DD. */
export function isoDate(d: Date): string {
  return dayKey(d)
}

/** *date* moved by *days* (calendar days, no time zone involved). */
export function addDays(date: string, days: number): string {
  const [y, m, d] = date.split('-').map(Number)
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10)
}

/** The Monday of *date*'s week. */
export function mondayOf(date: string): string {
  const [y, m, d] = date.split('-').map(Number)
  const wd = (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7   // 0 = Monday
  return addDays(date, -wd)
}

/** Every date from *start* to *end*, both included. */
export function rangeOf(start: string, end: string): string[] {
  const out: string[] = []
  for (let d = start; d <= end && out.length < 1000; d = addDays(d, 1)) out.push(d)
  return out
}
