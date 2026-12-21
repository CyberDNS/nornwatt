// A day of the year without the year (MM-DD, e.g. a season's first day).
export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** The days of each month (February with its leap day). */
export const MONTH_LENGTH = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]

export function parseMonthDay(value: unknown): { month: number, day: number } | null {
  const m = /^(\d{1,2})-(\d{1,2})$/.exec(String(value ?? '').trim())
  if (!m) return null
  const month = Number(m[1]), day = Number(m[2])
  return month >= 1 && month <= 12 && day >= 1 && day <= MONTH_LENGTH[month - 1] ? { month, day } : null
}
