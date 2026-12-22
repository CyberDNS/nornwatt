// The household's day classes in a learned consumption forecast
// (``day_types`` of /api/learned): whether the forecast uses them, and if
// not, why.

import type { DayClassEntry, DayTypesView } from './learned/types'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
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

const fmtKwh = (v: number) => t('learning.kwhPerDay', { value: `${v >= 0 ? '+' : '−'}${fmt(Math.abs(v), 2)}` })

/** The classes a forecast uses, by name, e.g. ``["Someone home all day"]``. */
export function usedClassLabels(view: View): string[] {
  const used = view?.used ?? []
  return used.map(c => backendText(view?.labels?.[c] ?? c))
}

/** Whether a learner uses day types (the badge in the list of models). */
export function usesDayTypes(item: { day_types?: View } | null | undefined): boolean {
  return (item?.day_types?.used?.length ?? 0) > 0
}

/** One line: whether the forecast uses day types, and if not, why. */
export function dayTypesHeadline(view: View): string {
  if (!view) return ''
  if (!view.configured) return t('learning.dayTypes.notConfigured')
  if (!view.evaluated) return t('learning.dayTypes.notEvaluated')
  const used = view.used ?? []
  if (used.length) {
    const parts = used.map(c => t('learning.dayTypes.classWithOffset', { name: backendText(view.labels?.[c] ?? c), offset: fmtKwh(view.offset_kwh?.[c] ?? 0) }))
    return t('learning.dayTypes.uses', { classes: parts.join(t('learning.listSeparator')) })
  }
  const classes = Object.values(view.classes ?? {})
  if (classes.length && classes.every(c => c.reason === 'too_few_days')) {
    return t('learning.dayTypes.tooFewDays')
  }
  return t('learning.dayTypes.noImprovement')
}

function result(entry: DayClassEntry, needed: number | undefined): string {
  if (entry.used) return entry.shape ? t('learning.dayTypes.result.usedWithShape') : t('learning.dayTypes.result.used')
  switch (entry.reason) {
    case 'too_few_days': return t('learning.dayTypes.result.tooFewDays', { days: entry.days ?? 0, needed: entry.needed ?? needed ?? 0 })
    case 'no_improvement': return t('learning.dayTypes.result.noImprovement')
    case 'worse_on_regular_days': return t('learning.dayTypes.result.worseOnRegular')
    default: return t('learning.dayTypes.result.notUsed')
  }
}

/** The table of the evaluation: each day class, then the regular days. */
export function dayClassRows(view: View): DayClassRow[] {
  if (!view?.evaluated) return []
  const rows: DayClassRow[] = Object.entries(view.classes ?? {}).map(([cls, e]) => ({
    cls,
    label: backendText(view.labels?.[cls] ?? cls),
    days: e.days ?? 0,
    maeWithout: e.mae_without ?? null,
    maeWith: e.mae_with ?? null,
    used: !!e.used,
    result: result(e, view.min_days),
  }))
  const reg = view.regular ?? {}
  rows.push({
    cls: 'regular', label: view.labels?.regular != null ? backendText(view.labels.regular) : t('learning.dayTypes.regular'), days: reg.days ?? 0,
    maeWithout: reg.mae_without ?? null, maeWith: reg.mae_with ?? null, used: false, result: '',
  })
  return rows
}
