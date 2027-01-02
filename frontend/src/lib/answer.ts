// The answer line of a page: in a few words, whether everything is fine and
// what happens next ("All fine · Battery starts charging · 02:00").  Built from
// what the page already has loaded: the alerts, the devices and the plan's
// next change.  Never a sentence; it does not repeat what the warnings of the
// bar at the bottom say (a problem is told there, so the line then only says what is
// next).
import type { Status } from '../api'
import type { Upcoming } from './comingNext'
import { bannerAlerts } from './alerts'
import { fmtWhen } from './format'
import { t } from '../i18n'

export type AnswerTone = 'ok' | 'neutral' | 'warn'

export interface Answer {
  tone: AnswerTone
  /** The parts, shown with " · " between them. */
  parts: string[]
}

export interface AnswerInput {
  /** How many devices the page is about; 0: nothing set up yet. */
  devices: number
  /** Active problems (alerts of warning or critical severity). */
  problems: number
  /** The plan's next change, null when nothing changes. */
  next: Upcoming | null
  /** Whether the plan (or the devices' plans) has loaded. */
  loaded: boolean
  /** Nornwatt only watches these devices: there is no plan to tell. */
  watched?: boolean
  now?: Date
}

/** What the warnings of the bar at the bottom already tell: its alerts, a configuration
 *  that needs fixing and the dry run. */
export function problemsOf(status: Status | null | undefined): number {
  return bannerAlerts(status?.alerts).length
    + (status?.configuration?.state === 'configuration_needed' ? 1 : 0) + (status?.dry_run ? 1 : 0)
}

/** "Battery starts charging · 02:00" */
export function nextWords(next: Upcoming, now: Date = new Date()): string {
  return t('common.answer.nextAt', { what: `${next.label} ${next.text}`, when: fmtWhen(next.at, now) })
}

export function answerOf({ devices, problems, next, loaded, watched = false, now = new Date() }: AnswerInput): Answer {
  if (devices === 0) return { tone: 'neutral', parts: [t('common.answer.noDevices')] }
  const what = next ? nextWords(next, now)
    : watched ? t('common.answer.onlyWatched')
      : loaded ? t('common.answer.nothingPlanned') : t('common.answer.waiting')
  // A problem is already among the warnings of the bar at the bottom: only what is next.
  if (problems > 0) return { tone: 'neutral', parts: [what] }
  return { tone: 'ok', parts: [t('common.answer.allFine'), what] }
}
