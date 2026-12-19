// The time range every savings view shows: the Savings page (timeline, levels,
// table) and the "What it saved" section of every device and group page.  One
// list, one value, kept in this browser like the comparison profile.
import { ref } from 'vue'

export interface Range { label: string, days: number }

export const SAVINGS_RANGES: readonly Range[] = [
  { label: 'Today', days: 1 }, { label: '3 d', days: 3 }, { label: '7 d', days: 7 },
  { label: '30 d', days: 30 }, { label: '90 d', days: 90 }, { label: '1 y', days: 365 },
]

/** What is shown when nothing is chosen yet. */
export const DEFAULT_RANGE: Range = SAVINGS_RANGES[2]

const KEY = 'nornwatt.savingsRange'

function stored(): Range {
  try {
    const days = Number(localStorage.getItem(KEY))
    return SAVINGS_RANGES.find(r => r.days === days) ?? DEFAULT_RANGE
  } catch {
    return DEFAULT_RANGE
  }
}

/** The range chosen in this browser. */
export const savingsRange = ref<Range>(stored())

export function chooseRange(r: Range): void {
  savingsRange.value = SAVINGS_RANGES.find(x => x.days === r.days) ?? DEFAULT_RANGE
  try {
    localStorage.setItem(KEY, String(savingsRange.value.days))
  } catch { /* private mode: for this page only */ }
}

/** The window in words for headings: "today", "last 30 days". */
export function rangeWords(r: Range = savingsRange.value): string {
  return r.days === 1 ? 'today' : `last ${r.days} days`
}

/** The header of a column of settled savings over the range: "Saved today",
 *  "Saved, last 30 days". */
export function savedHeader(r: Range = savingsRange.value): string {
  return r.days === 1 ? 'Saved today' : `Saved, ${rangeWords(r)}`
}
