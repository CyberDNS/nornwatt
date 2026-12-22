// A day of the year without the year (MM-DD, e.g. a season's first day).
import { t } from '../../i18n'

const MONTH_NAMES = [
  () => t('settings.month.jan'), () => t('settings.month.feb'), () => t('settings.month.mar'), () => t('settings.month.apr'),
  () => t('settings.month.may'), () => t('settings.month.jun'), () => t('settings.month.jul'), () => t('settings.month.aug'),
  () => t('settings.month.sep'), () => t('settings.month.oct'), () => t('settings.month.nov'), () => t('settings.month.dec'),
]
/** The short name of *month* (1 = January): "Nov". */
export const monthName = (month: number): string => MONTH_NAMES[month - 1]?.() ?? String(month)
/** The months, 1 … 12. */
export const MONTH_NUMBERS = Array.from({ length: 12 }, (_, i) => i + 1)
/** The days of each month (February with its leap day). */
export const MONTH_LENGTH = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]

export function parseMonthDay(value: unknown): { month: number, day: number } | null {
  const m = /^(\d{1,2})-(\d{1,2})$/.exec(String(value ?? '').trim())
  if (!m) return null
  const month = Number(m[1]), day = Number(m[2])
  return month >= 1 && month <= 12 && day >= 1 && day <= MONTH_LENGTH[month - 1] ? { month, day } : null
}
