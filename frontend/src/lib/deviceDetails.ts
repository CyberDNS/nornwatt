// A device's details page under Learning: where it is, how closely the
// device followed its plan (from the execution log), and the plan's reason
// slot by slot.
import type { ExecutionSlot, PlanStep } from '../api'
import { t } from '../i18n'
import { fmt } from './format'
import { learnedStatus } from './learned'
import type { LearnedEntry } from './learned/types'

/** The details page of a device or car (by device id or vehicle id). */
export function detailsLink(id: string): string {
  return `/learning/devices/${encodeURIComponent(id)}`
}

/** An old link to the learned section of a device or car page
 *  (`/devices/<id>#learned`, `/cars/<vehicle>#learned`): the details page
 *  it now points to, else null. */
export function learnedRedirect(path: string, hash: string): string | null {
  if (hash !== '#learned') return null
  const m = /^\/(?:devices|cars)\/([^/]+)$/.exec(path)
  return m ? detailsLink(decodeURIComponent(m[1])) : null
}

// ── plan vs. measured ──

/** A slot counts as followed when the measured power is within this of the
 *  plan (W), or within FOLLOW_SHARE of the planned power when that is more. */
export const FOLLOW_W = 200
export const FOLLOW_SHARE = 0.1

/** Did the device do what the plan wanted in this slot?  null: nothing to compare. */
export function followed(slot: Pick<ExecutionSlot, 'planned_w' | 'measured_w'>): boolean | null {
  if (slot.planned_w == null || slot.measured_w == null) return null
  const allowed = Math.max(FOLLOW_W, FOLLOW_SHARE * Math.abs(slot.planned_w))
  return Math.abs(slot.measured_w - slot.planned_w) <= allowed
}

/** How many slots could be compared, were controlled, followed the plan, were only watched. */
export function followStats(slots: ExecutionSlot[]): { compared: number, controlled: number, ok: number, observed: number } {
  const compared = slots.filter(s => followed(s) != null)
  const controlled = compared.filter(s => !s.observed)
  return {
    compared: compared.length,
    controlled: controlled.length,
    ok: controlled.filter(s => followed(s)).length,
    observed: compared.length - controlled.length,
  }
}

/** In a few words: how closely the device followed its plan over *slots*. */
export function followSummary(slots: ExecutionSlot[]): string {
  const { compared, controlled, ok } = followStats(slots)
  if (!compared) return t('learning.details.execution.summary.none')
  if (!controlled) return t('learning.details.execution.summary.observed')
  if (ok === controlled) return t('learning.details.execution.summary.all', { total: fmt(controlled) }, controlled)
  return t('learning.details.execution.summary.some', { n: fmt(ok), total: fmt(controlled) })
}

// ── why, slot by slot ──

export interface ReasonSpan {
  from: Date
  to: Date
  /** The plan's mode in these slots (run, charge_from_grid, idle, …). */
  mode: string
  /** The plan's reason of the span's first slot, as the server wrote it (null: none given). */
  reason: string | null
  slots: number
}

/** A reason with its figures left out: slots whose reasons differ only in
 *  the prices or amounts they quote give the same reason. */
export function reasonKey(reason: string | null | undefined): string {
  return (reason ?? '').replace(/[-+−]?\d[\d.,]*/g, '#')
}

/** The plan's steps after *now*, consecutive steps with the same mode and
 *  the same reason as one span.  *stepMinutes*: the length of the last step. */
export function reasonSpans(steps: PlanStep[], now: Date, stepMinutes = 15): ReasonSpan[] {
  const sorted = [...steps].sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts))
  const spans: ReasonSpan[] = []
  sorted.forEach((s, i) => {
    const from = new Date(s.ts)
    const to = i + 1 < sorted.length ? new Date(sorted[i + 1].ts) : new Date(from.getTime() + stepMinutes * 60_000)
    if (to <= now) return
    const last = spans.at(-1)
    if (last && last.mode === s.mode && reasonKey(last.reason) === reasonKey(s.reason)
      && last.to.getTime() === from.getTime()) {
      last.to = to
      last.slots += 1
    } else {
      spans.push({ from, to, mode: s.mode, reason: s.reason ?? null, slots: 1 })
    }
  })
  return spans
}

// ── the short line on a device page ──

/** The learning status of a device's models in plain words, null without models. */
export function learningLine(items: LearnedEntry[]): string | null {
  if (!items.length) return null
  const shown = items.map(i => learnedStatus(i).cls)
  if (shown.includes('pill-ok')) return t('learning.details.line.inUse')
  if (shown.includes('pill-warn')) return t('learning.details.line.learning')
  return t('learning.details.line.notEnough')
}

// ── the short form of a reason ──

export interface ReasonLead {
  /** What the row shows: what happens and at what price. */
  text: string
  /** True when part of the reason was left out: the row offers the whole. */
  cut: boolean
}

/** The end of a reason's first part: ": " or "; " (a time as "17:00" has no space after its colon). */
const SEPARATOR = /[:;]\s/

/**
 * The first part of a plan's reason ("Charging from grid at €0.21/kWh: …" →
 * "Charging from grid at €0.21/kWh"), the reason whole when it has none.
 * When the first part is one word that only names the state ("Idle: battery
 * full (95%), …"), the words after it up to the next comma or full stop.
 */
export function reasonLead(reason: string | null | undefined): ReasonLead {
  const full = (reason ?? '').trim()
  const at = full.search(SEPARATOR)
  if (at <= 0) return { text: full, cut: false }
  let lead = full.slice(0, at).trim()
  if (!/\s/.test(lead)) {
    const rest = full.slice(at + 1).trim()
    const end = rest.search(/[,;:.]\s|\.$/)
    lead = (end < 0 ? rest : rest.slice(0, end)).trim()
    lead = lead.charAt(0).toUpperCase() + lead.slice(1)
  }
  const bare = (s: string) => s.replace(/\.$/, '')
  return bare(lead) === bare(full) ? { text: full, cut: false } : { text: lead, cut: true }
}
