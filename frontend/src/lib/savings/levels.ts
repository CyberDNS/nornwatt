// "What each level brought": the steps between the built-in comparison
// levels as the server gives them (/api/savings/levels).  Every figure comes
// from there; this only splits them for drawing and words them.
import { fmtMoney } from '../money'
import { phrase, t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { fmtDateTime } from '../format'
import { measuredWords, type FigureState } from './index'

/** One step between neighbouring built-in levels. */
export interface LevelStep {
  id: string
  name: string
  /** The name with the levels folded into it ("Nornwatt (incl. night timer)"). */
  label: string
  from: string
  to: string
  /** Levels left out on this installation whose effect is in this step. */
  folded: string[]
  /** Levels left out because they are the same house as `from`. */
  same: string[]
  /** Settled saving of the step since the start, per point of `t`. */
  saved: number[]
  final: number | null
  /** Money still open at the end of the window, never part of `saved`. */
  open: number | null
}

export interface Levels {
  window_start: string
  start: string
  since: string | null
  /** Whether the levels have a measured result in the range (server: level_figures). */
  state?: FigureState
  now: string
  days: number
  step_minutes: number
  pending: string[]
  levels: { key: string, name: string, since: string | null }[]
  t: string[]
  steps: LevelStep[]
  total: { against: string, saved: number[], final: number | null, open: number | null }
}

/** The colour token of each step: what the level adds. */
export const STEP_COLOUR: Record<string, 'solar' | 'battery' | 'home' | 'car' | 'saving'> = {
  pv: 'solar', battery: 'battery', night_timer: 'home', smart_wallbox: 'car', nornwatt: 'saving',
}

/** A series split by sign, to stack the positive parts upwards from zero and
 *  the negative parts downwards: a step below zero shows below zero, and
 *  never takes from another step's band. */
export function splitSigns(values: number[]): { up: number[], down: number[] } {
  return { up: values.map(v => Math.max(0, v)), down: values.map(v => Math.min(0, v)) }
}

/** The crosshair of point *k*: each step's cumulative money, then the total
 *  (*totalWords*: its words, translated once for all the points). */
export function hoverText(steps: LevelStep[], total: number[], k: number,
  totalWords: (amount: string) => string = phrase('savings.levels.totalHover', 'amount')): string {
  const lines = steps.map(s => `${backendText(s.label)} ${fmtMoney(s.saved[k] ?? 0, true)}`)
  lines.push(`<b>${totalWords(fmtMoney(total[k] ?? 0, true))}</b>`)
  return lines.reverse().join('<br>')
}

/** What a step spans, for its help: what the level above saved over the
 *  one below, with the levels folded into it. */
export function spanWords(s: LevelStep): string {
  // The levels' names come from the server; "the real house …" is not quoted.
  const to = backendText(s.to)
  const from = backendText(s.from)
  const out = [s.to.startsWith('the ')
    ? t('savings.levels.spanTo', { to, from })
    : t('savings.levels.spanToQuoted', { to, from })]
  if (s.folded.length) {
    const levels = s.folded.map(n => t('savings.levels.quoted', { name: backendText(n) }))
      .reduce((first, second) => t('savings.levels.and', { first, second }))
    out.push(t('savings.levels.folded', { levels }))
  }
  return out.join(' ')
}

/** Whether the panel shows its figures: not before the levels have a
 *  measured result (none in the range, or their first day). */
export function levelsShown(d: Levels | null): boolean {
  return !!d && d.t.length > 0 && d.state !== 'not_measured' && d.state !== 'measuring'
}

/** The panel's note on where the figures start, or why there are none. */
export function startNote(d: Levels | null): string | null {
  if (!d) return null
  if (d.pending.length) return t('savings.levels.pending', { levels: d.pending.map(backendText).join(', ') })
  if (d.state === 'measuring' && d.since) return measuredWords(null, d.state, d.since).text
  if (!d.since) return t('savings.levels.notAllData')
  if (d.state === 'not_measured') return measuredWords(null, d.state, d.since).text
  if (new Date(d.since).getTime() <= new Date(d.window_start).getTime()) return null
  const at = fmtDateTime(d.since)
  return t('savings.levels.dataFrom', { at })
}
