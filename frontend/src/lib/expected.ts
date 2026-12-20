// A car that is not plugged in: the session the plan expects (server
// ``_expected_sessions``) or why there is none, as one note next to its chart.
import { fmtWhen } from './format'

export interface ExpectedEvening { at: string, soc_pct: number, probability: number }

export interface ExpectedSession {
  charger_id: string
  from: string | null
  soc_pct: number
  probability: number | null
  target_soc_pct: number
  target_by: string
  /** ``habits`` (its first likely evening), ``override`` (an unlikely evening
   *  before a day override) or ``assumed`` (no learned habits: plugged in now). */
  basis?: string | null
  /** ``weekly``, ``override`` or ``learned`` (the learned need). */
  target_source?: string | null
  /** The unlikely evenings before it. */
  skipped?: ExpectedEvening[]
}

export interface NotExpected {
  reason: 'no_target' | 'unlikely' | 'away' | 'charger_taken' | 'charger_claimed' | 'no_charger' | 'no_soc' | string
  charger_id?: string | null
  by?: string | null
  by_label?: string | null
  evenings?: ExpectedEvening[]
  /** ``away``: when it is expected back. */
  back?: string | null
}

const pct = (p: number) => `${Math.round(p * 100)} %`

/** "tonight" for an evening of today, else its day and time. */
function evening(at: string, now: Date): string {
  const d = new Date(at)
  return d.toDateString() === now.toDateString() ? 'tonight' : fmtWhen(d, now)
}

/** The note for a car that is not plugged in; null for a car that is. */
export function expectedNote(
  expected: ExpectedSession | null | undefined,
  notExpected: NotExpected | null | undefined,
  now: Date = new Date(),
  label: (id: string) => string = id => id,
): string | null {
  if (expected) {
    const at = expected.from ? fmtWhen(expected.from, now) : 'now'
    const soc = `${Math.round(expected.soc_pct)} %`
    const first = expected.skipped?.[0]
    const before = first ? `probably not plugged in ${evening(first.at, now)} (${pct(first.probability)}), ` : ''
    const p = expected.probability
    let text: string
    if (expected.basis === 'assumed') {
      text = `Not plugged in: assumed plugged in from ${at} with its ${soc} (no learned driving habits to go by).`
    } else if (expected.basis === 'return') {
      text = `Away: expected back ${at} with about ${soc} (its reserve).`
    } else if (expected.basis === 'override') {
      text = `Not plugged in, counted on from ${at} for the day override`
        + (p != null ? ` (by its habits only ${pct(p)} likely)` : '') + `, with about ${soc}.`
    } else {
      text = `Not plugged in, ${before}expected ${at}` + (p != null ? ` (${pct(p)} likely)` : '')
        + `, with about ${soc}.`
    }
    return `${text} Nothing is charged until it is really plugged in.`
  }
  if (!notExpected) return null
  switch (notExpected.reason) {
    case 'unlikely': {
      const first = notExpected.evenings?.[0]
      return first
        ? `Not plugged in, probably not plugged in ${evening(first.at, now)} (${pct(first.probability)}) `
          + 'nor on the other evenings the plan reaches: nothing planned.'
        : 'Not plugged in, and no evening the plan reaches is likely: nothing planned.'
    }
    case 'away':
      return notExpected.back
        ? `Away until ${fmtWhen(notExpected.back, now)}: nothing planned before it is back.`
        : 'Away: nothing planned before it is back.'
    case 'no_target':
      return 'Not plugged in, and no target, day override or learned need to charge towards: nothing planned.'
    case 'charger_taken':
      return 'Not plugged in, and its charger is in use by another car: nothing planned.'
    case 'charger_claimed':
      return `Not plugged in: ${notExpected.by_label ?? (notExpected.by ? label(notExpected.by) : 'another car')} is expected at its charger first.`
    case 'no_charger':
      return 'Not plugged in, and no charger is assigned to it: nothing planned.'
    case 'no_soc':
      return 'Not plugged in, and its charge level is unknown: nothing planned.'
    default:
      return 'Not plugged in: charging is planned once the car is connected.'
  }
}
