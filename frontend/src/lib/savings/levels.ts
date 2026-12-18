// "What each level brought": the steps between the built-in comparison
// levels as the server gives them (/api/savings/levels).  Every figure comes
// from there; this only splits them for drawing and words them.
import { signed } from './index'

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

/** The crosshair of point *k*: each step's cumulative euros, then the total. */
export function hoverText(steps: LevelStep[], total: number[], k: number): string {
  const lines = steps.map(s => `${s.label} ${signed(s.saved[k] ?? 0, 2)} €`)
  lines.push(`<b>Total ${signed(total[k] ?? 0, 2)} €</b>`)
  return lines.reverse().join('<br>')
}

/** What a step spans, for its help: what the level above saved over the
 *  one below, with the levels folded into it. */
export function spanWords(s: LevelStep): string {
  const to = s.to.startsWith('the ') ? s.to : `"${s.to}"`
  let out = `What ${to} saved over "${s.from}", summed from the start of the range.`
  if (s.folded.length) out += ` Includes ${s.folded.map(n => `"${n}"`).join(' and ')}, left out here because there is no PV surplus to charge from.`
  return out
}

/** The panel's note on where the figures start, or why there are none. */
export function startNote(d: Levels | null): string | null {
  if (!d) return null
  if (d.pending.length) return `${d.pending.join(', ')}: being recomputed from the history; the figures follow once that is done.`
  if (!d.since) return 'Not every level has data yet.'
  if (new Date(d.since).getTime() <= new Date(d.window_start).getTime()) return null
  const at = new Date(d.since).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
  return `Every level has data from ${at} on: the figures start there.`
}
