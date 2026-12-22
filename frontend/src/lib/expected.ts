// A car that is not plugged in: the session the plan expects (server
// ``_expected_sessions``) or why there is none, as one note next to its chart.
import { t } from '../i18n'
import { daysFrom, fmt, fmtPct, fmtWhen } from './format'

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

const pct = (p: number) => fmtPct(p, 0)

/** "tonight" for an evening of today, else its day and time. */
function evening(at: string, now: Date): string {
  const d = new Date(at)
  return daysFrom(d, now) === 0 ? t('devices.expected.tonight') : fmtWhen(d, now)
}

/** The note for a car that is not plugged in; null for a car that is. */
export function expectedNote(
  expected: ExpectedSession | null | undefined,
  notExpected: NotExpected | null | undefined,
  now: Date = new Date(),
  label: (id: string) => string = id => id,
): string | null {
  if (expected) {
    const at = expected.from ? fmtWhen(expected.from, now) : t('devices.expected.now')
    const soc = fmt(Math.round(expected.soc_pct), 0)
    const first = expected.skipped?.[0]
    const p = expected.probability
    let text: string
    if (expected.basis === 'assumed') {
      text = t('devices.expected.assumed', { at, soc })
    } else if (expected.basis === 'return') {
      text = t('devices.expected.back', { at, soc })
    } else if (expected.basis === 'override') {
      text = p != null
        ? t('devices.expected.overrideLikely', { at, soc, p: pct(p) })
        : t('devices.expected.override', { at, soc })
    } else {
      const skipped = first ? { evening: evening(first.at, now), skippedP: pct(first.probability) } : null
      text = skipped
        ? p != null
          ? t('devices.expected.afterSkippedLikely', { ...skipped, at, soc, p: pct(p) })
          : t('devices.expected.afterSkipped', { ...skipped, at, soc })
        : p != null
          ? t('devices.expected.habitsLikely', { at, soc, p: pct(p) })
          : t('devices.expected.habits', { at, soc })
    }
    return t('devices.expected.notCharged', { text })
  }
  if (!notExpected) return null
  switch (notExpected.reason) {
    case 'unlikely': {
      const first = notExpected.evenings?.[0]
      return first
        ? t('devices.expected.unlikely', { evening: evening(first.at, now), p: pct(first.probability) })
        : t('devices.expected.noLikelyEvening')
    }
    case 'away':
      return notExpected.back
        ? t('devices.expected.awayUntil', { at: fmtWhen(notExpected.back, now) })
        : t('devices.expected.away')
    case 'no_target':
      return t('devices.expected.noTarget')
    case 'charger_taken':
      return t('devices.expected.chargerTaken')
    case 'charger_claimed': {
      const car = notExpected.by_label ?? (notExpected.by ? label(notExpected.by) : t('devices.expected.anotherCar'))
      return t('devices.expected.chargerClaimed', { car })
    }
    case 'no_charger':
      return t('devices.expected.noCharger')
    case 'no_soc':
      return t('devices.expected.noSoc')
    default:
      return t('devices.expected.notPluggedIn')
  }
}
