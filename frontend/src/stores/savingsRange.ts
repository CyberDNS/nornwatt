// The time range every savings view shows: one value, kept in this browser
// like the comparison profile (lib/savingsRange has the list).
import type { Range } from '../lib/savingsRange'
import { ref } from 'vue'
import { DEFAULT_RANGE, SAVINGS_RANGES } from '../lib/savingsRange'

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
