// The week of a time-of-use tariff as the config UI previews it: which
// period applies at each quarter hour, plus the gaps and overlaps.  Mirrors
// parse_schedule (plugins/time_of_use/schedule.py) for the table itself; the
// server still checks everything when the form is validated.
import { t } from '../../i18n'
import { weekdayName } from '../../lib/format'
import { DAYS, parseDays } from './weekdays'

/** A (day, quarter) pair of the week. */
export type Slot = [day: number, quarter: number]
/** The index of the period that applies, null = not covered, -1 = overlap. */
export type Cell = number | null
export interface Overlap { a: number | null, b: number, slots: Slot[] }
export interface Week { table: Cell[][], names: string[], defaults: number[], overlaps: Overlap[] }
export interface Run<T> { start: number, end: number, cell: T }
/** A window as the config holds it. */
interface Window { days?: unknown, all_day?: boolean, from?: string, to?: string }
interface Period { name?: unknown, default?: unknown, windows?: unknown }

export const SLOTS_PER_DAY = 96
/** The short name of day *d* of the week (0 = Monday): "Mon". */
export const dayName = (d: number): string => weekdayName((d + 1) % 7, false)

// "HH:MM" → quarter index (0 … 96), null when not a quarter-hour time.
export function parseTime(text: unknown, allow24 = false): number | null {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(text ?? '').trim())
  if (!m) return null
  const h = Number(m[1]), min = Number(m[2])
  if (h === 24 && min === 0 && allow24) return SLOTS_PER_DAY
  if (h > 23 || min > 59 || min % 15) return null
  return (h * 60 + min) / 15
}

export const formatQuarter = (q: number): string => `${String(Math.floor(q / 4)).padStart(2, '0')}:${String((q % 4) * 15).padStart(2, '0')}`

// The (day, quarter) pairs one window covers; [] for an incomplete window.
function windowSlots(value: unknown): Slot[] {
  if (!value || typeof value !== 'object') return []
  const win = value as Window
  const days = parseDays(win.days)
  if (!days) return []
  let quarters: number[]
  if (win.all_day) {
    quarters = [...Array(SLOTS_PER_DAY).keys()]
  } else {
    const start = parseTime(win.from), end = parseTime(win.to, true)
    if (start == null || end == null || start === end % SLOTS_PER_DAY) return []
    quarters = start < end
      ? Array.from({ length: end - start }, (_, i) => start + i)
      : [...Array(end).keys(), ...Array.from({ length: SLOTS_PER_DAY - start }, (_, i) => start + i)]
  }
  return [...days].flatMap(d => quarters.map((q): Slot => [d, q]))
}

// periods (the config list) → { table, names, defaults, overlaps }:
//   table[day][quarter]  index of the period, null = not covered, -1 = overlap
//   overlaps             [{ a, b, slots: [[day, quarter], …] }]
export function buildWeek(periods: unknown): Week {
  const list: (Period | null | undefined)[] = Array.isArray(periods) ? periods : []
  const table: Cell[][] = DAYS.map(() => Array<Cell>(SLOTS_PER_DAY).fill(null))
  const names = list.map((p, i) => (p?.name ? String(p.name) : t('settings.tou.period', { n: i + 1 })))
  const defaults = list.flatMap((p, i) => (p?.default ? [i] : []))
  const overlaps = new Map<string, Overlap>()
  list.forEach((p, idx) => {
    for (const win of Array.isArray(p?.windows) ? p.windows : []) {
      for (const [d, q] of windowSlots(win)) {
        const other = table[d][q]
        if (other === null) table[d][q] = idx
        else if (other !== idx) {
          const owner = other === -1 ? null : other
          const key = `${owner ?? '?'}|${idx}`
          if (!overlaps.has(key)) overlaps.set(key, { a: owner, b: idx, slots: [] })
          overlaps.get(key)!.slots.push([d, q])
          table[d][q] = -1
        }
      }
    }
  })
  if (defaults.length === 1) {
    for (const day of table) day.forEach((c, q) => { if (c === null) day[q] = defaults[0] })
  }
  return { table, names, defaults, overlaps: [...overlaps.values()] }
}

// One day of the table as runs of equal cells: [{ start, end, cell }].
export function runs<T>(day: T[]): Run<T>[] {
  const out: Run<T>[] = []
  day.forEach((cell, q) => {
    const last = out[out.length - 1]
    if (last && last.cell === cell) last.end = q + 1
    else out.push({ start: q, end: q + 1, cell })
  })
  return out
}

// Slots → "Mon 06:00–22:00, Tue 06:00–22:00 …" (at most `max` ranges).
export function describeSlots(slots: Slot[], max = 3): string {
  const byDay = DAYS.map(() => Array<boolean>(SLOTS_PER_DAY).fill(false))
  for (const [d, q] of slots) byDay[d][q] = true
  const ranges: string[] = []
  byDay.forEach((day, d) => {
    for (const r of runs(day)) {
      if (r.cell) ranges.push(t('settings.tou.range', { day: dayName(d), from: formatQuarter(r.start), to: formatQuarter(r.end) }))
    }
  })
  const list = ranges.slice(0, max).join(', ')
  return ranges.length > max ? t('settings.tou.more', { list, n: ranges.length - max }) : list
}

// What is wrong with the week, in plain words (empty = every quarter hour of
// the week has exactly one price).
export function weekProblems(week: Week): string[] {
  const out: string[] = []
  if (week.defaults.length > 1) {
    out.push(t('settings.tou.twoDefaults', { names: week.defaults.map(i => week.names[i]).join(', ') }))
  }
  for (const o of week.overlaps) {
    out.push(o.a == null
      ? t('settings.tou.overlapOther', { name: week.names[o.b], slots: describeSlots(o.slots) })
      : t('settings.tou.overlap', { a: week.names[o.a], b: week.names[o.b], slots: describeSlots(o.slots) }))
  }
  const gaps: Slot[] = []
  week.table.forEach((day, d) => day.forEach((c, q) => { if (c === null) gaps.push([d, q]) }))
  if (gaps.length && week.defaults.length <= 1) {
    out.push(t('settings.tou.gaps', { slots: describeSlots(gaps) }))
  }
  return out
}
