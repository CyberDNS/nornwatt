// The time ranges every savings view offers: the Savings page (timeline,
// levels, table) and the "What it saved" section of every device and group
// page.  The one chosen is in stores/savingsRange.  A range's label is read
// from the catalogue each time it is shown.
import { t } from '../i18n'
import { fmt } from './format'

export interface Range { readonly label: string, days: number }

const inDays = (days: number): Range => ({ days, get label() { return t('shell.savingsRange.days', { n: fmt(days) }) } })

export const SAVINGS_RANGES: readonly Range[] = [
  { days: 1, get label() { return t('shell.savingsRange.today') } }, inDays(3), inDays(7),
  inDays(30), inDays(90), { days: 365, get label() { return t('shell.savingsRange.year', { n: fmt(1) }) } },
]

/** What is shown when nothing is chosen yet. */
export const DEFAULT_RANGE: Range = SAVINGS_RANGES[2]

/** The window in words for headings: "today", "last 30 days". */
export function rangeWords(r: Range): string {
  return r.days === 1 ? t('shell.savingsRange.todayWords') : t('shell.savingsRange.lastDays', { n: fmt(r.days) }, r.days)
}

/** The header of a column of settled savings over the range: "Saved today",
 *  "Saved, last 30 days". */
export function savedHeader(r: Range): string {
  return r.days === 1 ? t('shell.savingsRange.savedToday') : t('shell.savingsRange.savedLastDays', { n: fmt(r.days) }, r.days)
}
