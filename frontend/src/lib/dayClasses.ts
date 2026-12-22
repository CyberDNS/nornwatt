// The household's day classes in a learned consumption forecast
// (``day_types`` of /api/learned): whether the forecast uses them, and if
// not, why.

import type { DayClassEntry, DayTypesView } from './learned/types'
import { fmt } from './format'

type View = DayTypesView | null | undefined

export interface DayClassRow {
  cls: string
  label: string
  days: number
  maeWithout: number | null
  maeWith: number | null
  used: boolean
  result: string
}

const fmtKwh = (v: number) => `${v >= 0 ? '+' : '−'}${fmt(Math.abs(v), 2)} kWh/day`

/** The classes a forecast uses, by name, e.g. ``["Someone home all day"]``. */
export function usedClassLabels(view: View): string[] {
  const used = view?.used ?? []
  return used.map(c => view?.labels?.[c] ?? c)
}

/** Whether a learner uses day types (the badge in the list of models). */
export function usesDayTypes(item: { day_types?: View } | null | undefined): boolean {
  return (item?.day_types?.used?.length ?? 0) > 0
}

/** One line: whether the forecast uses day types, and if not, why. */
export function dayTypesHeadline(view: View): string {
  if (!view) return ''
  if (!view.configured) return 'Day types are not configured: this forecast knows weekdays and weekends only.'
  if (!view.evaluated) return 'Day types are set up; the next refit checks whether they improve this forecast.'
  const used = view.used ?? []
  if (used.length) {
    const parts = used.map(c => `${view.labels?.[c] ?? c} (${fmtKwh(view.offset_kwh?.[c] ?? 0)})`)
    return `Uses day types: ${parts.join(', ')}.`
  }
  const classes = Object.values(view.classes ?? {})
  if (classes.length && classes.every(c => c.reason === 'too_few_days')) {
    return 'Does not use day types yet: too few labelled days.'
  }
  return 'Does not use day types: they do not improve this forecast.'
}

function result(entry: DayClassEntry, needed: number | undefined): string {
  if (entry.used) return entry.shape ? 'Used, with its own hourly shape' : 'Used'
  switch (entry.reason) {
    case 'too_few_days': return `Too few days: ${entry.days} of ${entry.needed ?? needed}`
    case 'no_improvement': return 'Not used: no improvement'
    case 'worse_on_regular_days': return 'Not used: worse on regular days'
    default: return 'Not used'
  }
}

/** The table of the evaluation: each day class, then the regular days. */
export function dayClassRows(view: View): DayClassRow[] {
  if (!view?.evaluated) return []
  const rows: DayClassRow[] = Object.entries(view.classes ?? {}).map(([cls, e]) => ({
    cls,
    label: view.labels?.[cls] ?? cls,
    days: e.days ?? 0,
    maeWithout: e.mae_without ?? null,
    maeWith: e.mae_with ?? null,
    used: !!e.used,
    result: result(e, view.min_days),
  }))
  const reg = view.regular ?? {}
  rows.push({
    cls: 'regular', label: view.labels?.regular ?? 'Regular day', days: reg.days ?? 0,
    maeWithout: reg.mae_without ?? null, maeWith: reg.mae_with ?? null, used: false, result: '',
  })
  return rows
}
