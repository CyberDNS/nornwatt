// The time ranges every savings view offers: the Savings page (timeline,
// levels, table) and the "What it saved" section of every device and group
// page.  The one chosen is in stores/savingsRange.
export interface Range { label: string, days: number }

export const SAVINGS_RANGES: readonly Range[] = [
  { label: 'Today', days: 1 }, { label: '3 d', days: 3 }, { label: '7 d', days: 7 },
  { label: '30 d', days: 30 }, { label: '90 d', days: 90 }, { label: '1 y', days: 365 },
]

/** What is shown when nothing is chosen yet. */
export const DEFAULT_RANGE: Range = SAVINGS_RANGES[2]

/** The window in words for headings: "today", "last 30 days". */
export function rangeWords(r: Range): string {
  return r.days === 1 ? 'today' : `last ${r.days} days`
}

/** The header of a column of settled savings over the range: "Saved today",
 *  "Saved, last 30 days". */
export function savedHeader(r: Range): string {
  return r.days === 1 ? 'Saved today' : `Saved, ${rangeWords(r)}`
}
