// A car's driving habits: the rows of the weekday and day-type tables and
// the chart of the energy used per day.
import { t } from '../../i18n'
import { fmtDistance, weekdayName } from '../format'
import type { FitColours } from './colours'
import type { Habit, HabitDay, HabitsModel, Trace } from './types'
import { hoverX, plotFormat } from '../plotTime'

const ISO_WEEKDAYS = [1, 2, 3, 4, 5, 6, 7]
/** The long name of an ISO weekday (7: Sunday). */
const isoWeekdayName = (iso: number) => weekdayName(iso % 7, true)
// core/day_types: the fixed set, in its order, and how each is shown.
const DAY_TYPE_NAMES = (): Record<string, string> => ({
  working_away: t('learning.habits.dayType.workingAway'), home_office: t('learning.habits.dayType.homeOffice'),
  day_off: t('learning.habits.dayType.dayOff'), public_holiday: t('learning.habits.dayType.publicHoliday'),
  away: t('learning.habits.dayType.away'), journey: t('learning.habits.dayType.journey'),
})
const NO_TRIP_WITHOUT_DAYS = new Set(['public_holiday', 'day_off'])
const NOT_LEARNED = new Set(['away', 'journey'])
const QUANTILE_TEXT = (): Record<number, string> => ({
  50: t('learning.habits.quantile.p50'), 80: t('learning.habits.quantile.p80'), 95: t('learning.habits.quantile.p95'),
})
const DAY_MS = 86400000

/** A row of the weekday table. */
export interface WeekdayRow extends Habit {
  name: string
  /** ISO weekday. */
  wd: number
}

/** A row of the day-type table: a type over all its weekdays (``wd`` 0), one
 *  of its weekdays, or a type that has no habit (``note`` says what applies). */
export interface DayTypeRow extends Habit {
  key: string
  /** The type's name; empty on the rows of its weekdays. */
  type: string
  weekday: string
  wd?: number
  note?: string
}

/** What the plan takes as a day's energy, in words. */
export function quantileText(quantile: number | undefined): string {
  const texts = QUANTILE_TEXT()
  return texts[quantile ?? 80] ?? texts[80]
}

/** Monday to Sunday, each with what was learned for it (nothing: only its name). */
export function weekdayRows(model: HabitsModel | null): WeekdayRow[] {
  const w = model?.weekdays ?? {}
  return ISO_WEEKDAYS.map(d => ({ name: isoWeekdayName(d), ...(w[String(d)] ?? {}), wd: d }))
}

/** Per day type: all its days, then each weekday with enough days of it;
 *  a type with too few days says what the plan uses instead.  A type
 *  without days and without a habit is left out. */
export function dayTypeRows(model: HabitsModel | null, days: HabitDay[]): DayTypeRow[] {
  const counts: Record<string, number> = {}
  for (const d of days) if (d.day_type) counts[d.day_type] = (counts[d.day_type] ?? 0) + 1
  const out: DayTypeRow[] = []
  const allDays = t('learning.habits.allDays')
  for (const [type, name] of Object.entries(DAY_TYPE_NAMES())) {
    const alone = model?.types?.[type]
    const byWd = model?.by_type?.[type] ?? {}
    if (!counts[type] && !alone) continue
    if (NOT_LEARNED.has(type)) {
      out.push({ key: type, type: name, weekday: allDays, days: counts[type], note: t('learning.habits.note.notLearned') })
      continue
    }
    if (!alone) {
      out.push({ key: type, type: name, weekday: allDays, days: counts[type],
        note: NO_TRIP_WITHOUT_DAYS.has(type) ? t('learning.habits.note.noTrip') : t('learning.habits.note.weekdayModel') })
      continue
    }
    out.push({ ...alone, key: type, type: name, weekday: allDays, wd: 0 })
    for (const wd of ISO_WEEKDAYS) {
      const h = byWd[String(wd)]
      if (h) out.push({ ...h, key: `${type}-${wd}`, type: '', weekday: isoWeekdayName(wd), wd })
    }
  }
  return out
}

/** Whether any row shows a value borrowed from a wider level. */
export function anyBorrowed(rows: Habit[]): boolean {
  return rows.some(r => r.origin && Object.keys(r.origin).length > 0)
}

export const HABIT_LAYOUT = () => ({
  barmode: 'overlay', bargap: 0.15,
  xaxis: { type: 'date', tickformat: plotFormat('dayDate') },
  yaxis: { title: t('learning.habits.chart.axis') },
})

/** The days with a known energy as bars, grouped by where the energy came
 *  from and whether the day was left out; a group without days is left out. */
export function habitTraces(allDays: HabitDay[], C: FitColours): Trace[] {
  const days = allDays.filter(d => d.kwh != null)
  const group = (name: string, color: string, keep: (d: HabitDay) => boolean | undefined): Trace | null => {
    const rows = days.filter(keep)
    return rows.length ? {
      // An explicit width: a trace with a single day would get almost none.
      name, type: 'bar', marker: { color }, x: rows.map(d => d.day), y: rows.map(d => d.kwh),
      width: rows.map(() => 0.8 * DAY_MS),
      customdata: rows.map(d => (d.km == null ? '' : ` · ${fmtDistance(d.km, 0)}`)),
      hovertemplate: `${hoverX('dayDate')} · %{y:.1f} kWh%{customdata}<extra>` + name + '</extra>',
    } : null
  }
  return [
    group(t('learning.habits.chart.fromSoc'), C.actual, d => d.source === 'soc' && !d.outlier && !d.excluded),
    group(t('learning.habits.chart.fromOdometer'), C.odometer, d => d.source === 'odometer' && !d.outlier && !d.excluded),
    group(t('learning.habits.chart.longTrip'), C.outlier, d => d.outlier),
    group(t('learning.habits.chart.excluded'), C.excluded, d => d.excluded && !d.outlier),
  ].filter((tr): tr is Trace => tr != null)
}
