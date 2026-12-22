// What the on/off cycle of a device that runs and pauses (a heat pump, a
// freezer) expects now: when its current run or pause likely ends, in words
// and as marks on a chart.  The data comes from the learned forecast
// (/api/learned ``cycle``, a device timeline's ``cycle``).
import { t } from '../i18n'
import { fmt, fmtTime } from './format'
import { plotTime } from './plotTime'
import { withAlpha } from './chartTheme'

/** When the current state likely ends: the median and the middle half;
 *  null when the model does not place it within the corrected window. */
export interface CycleEnd {
  p25: string | null
  p50: string | null
  p75: string | null
}

/** The on/off cycle correction in use now. */
export interface CycleNow {
  /** Running (true) or paused. */
  on: boolean
  since: string
  minutes: number
  /** The end of the window the correction shapes. */
  until: string
  end: CycleEnd
  /** A running device: when its next run likely starts. */
  next_start?: string | null
  /** A paused device: how long the run it starts likely lasts (minutes). */
  run_min?: number | null
}

/** "likely stops around 07:45 (07:30–08:05), next start around 09:40", or
 *  for a paused device "likely starts around 08:10 (…), runs about 70 min".
 *  A time the model does not place within the window is "after" its end. */
export function cycleTimesText(c: CycleNow): string {
  const after = t('devices.cycle.after', { time: fmtTime(c.until) })
  let text: string
  if (c.end.p50) {
    const time = fmtTime(c.end.p50)
    if (c.end.p25) {
      const range = { time, from: fmtTime(c.end.p25), to: c.end.p75 ? fmtTime(c.end.p75) : after }
      text = c.on ? t('devices.cycle.stopsAroundRange', range) : t('devices.cycle.startsAroundRange', range)
    } else {
      text = c.on ? t('devices.cycle.stopsAround', { time }) : t('devices.cycle.startsAround', { time })
    }
  } else {
    const time = fmtTime(c.until)
    text = c.on ? t('devices.cycle.runsUntil', { time }) : t('devices.cycle.pausedUntil', { time })
  }
  if (c.on && c.next_start) text = t('devices.cycle.withNextStart', { text, time: fmtTime(c.next_start) })
  if (!c.on && c.run_min && c.end.p50) text = t('devices.cycle.withRun', { text, n: fmt(c.run_min, 0) })
  return text
}

/** The short label of the marker: "likely stops ~07:45". */
export function cycleMarkerText(c: CycleNow): string | null {
  if (!c.end.p50) return null
  const time = fmtTime(c.end.p50)
  return c.on ? t('devices.cycle.markerStops', { time }) : t('devices.cycle.markerStarts', { time })
}

/** The crosshair text of a corrected slot: "on/off cycle: 72 % likely still
 *  running", once the current state has probably ended "… likely paused"
 *  or "… likely running again". */
export function cycleSlotText(on: boolean, hold: number, pOn: number): string {
  const pct = (p: number) => ({ pct: fmt(Math.round(p * 100), 0) })
  if (hold >= 0.5) return on ? t('devices.cycle.slot.stillRunning', pct(hold)) : t('devices.cycle.slot.stillPaused', pct(hold))
  if (pOn >= 0.5) return on ? t('devices.cycle.slot.runningAgain', pct(pOn)) : t('devices.cycle.slot.running', pct(pOn))
  return on ? t('devices.cycle.slot.paused', pct(1 - pOn)) : t('devices.cycle.slot.pausedAgain', pct(1 - pOn))
}

type Shape = Record<string, unknown>

/** The window the cycle corrects (a light tint from *now* to its end) and
 *  when the current state likely ends (a dashed line with a label, the
 *  middle half as a faint band), between *y0* and *y1* of the paper (a lane). */
export function cycleMarks(
  c: CycleNow, now: string, y0: number, y1: number, color: string,
): { shapes: Shape[], annotations: Shape[] } {
  const shapes: Shape[] = []
  const annotations: Shape[] = []
  const from = plotTime(now)
  const to = plotTime(c.until)
  if (to <= from) return { shapes, annotations }
  shapes.push({ type: 'rect', xref: 'x', yref: 'paper', x0: from, x1: to, y0, y1, layer: 'below',
    line: { width: 0 }, fillcolor: withAlpha(color, 0.1) })
  const label = cycleMarkerText(c)
  const p50 = c.end.p50
  if (!p50 || !label) return { shapes, annotations }
  const x = plotTime(p50)
  const lo = c.end.p25 ? plotTime(c.end.p25) : x
  const hi = c.end.p75 ? plotTime(c.end.p75) : to
  if (hi > lo) {
    shapes.push({ type: 'rect', xref: 'x', yref: 'paper', x0: lo, x1: hi, y0, y1, layer: 'below',
      line: { width: 0 }, fillcolor: withAlpha(color, 0.12) })
  }
  shapes.push({ type: 'line', xref: 'x', yref: 'paper', x0: x, x1: x, y0, y1,
    line: { color, width: 1.2, dash: 'dash' } })
  annotations.push({ x, xref: 'x', y: y1, yref: 'paper', yanchor: 'top', xanchor: 'left', xshift: 3, yshift: -12,
    text: label, showarrow: false, font: { size: 10, color } })
  return { shapes, annotations }
}
