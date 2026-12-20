// Dates of the Calendar page (views/CalendarView.vue), as local ISO dates
// (YYYY-MM-DD), the form the calendar API uses.

/** Where a day type came from (core/day_types.SOURCE_LABELS). */
export const DAY_TYPE_SOURCES: Record<string, string> = {
  manual: 'entered by hand',
  calendar: 'calendar',
  holiday: 'public holiday',
  default: 'working weekday',
  household: 'household',
  people: 'from its people',
  named: 'assigned to this car',
}

/** The local date of *d* as YYYY-MM-DD. */
export function isoDate(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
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
