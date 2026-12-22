// Rules that map calendar events to day types (core/calendar_source), as the
// `calendars:` section of config.yaml writes them.
import { t } from '../i18n'
import { fmt } from './format'

export interface CalendarRule {
  match?: 'equals' | 'contains' | 'starts_with' | 'regex' | 'calendar'
  title?: string
  calendar?: string | null
  day_type: string
  car?: string | null
}

export interface CalendarSource {
  entity: string
  owner?: string | null
}

export interface CalendarsSection {
  sources?: CalendarSource[]
  rules?: CalendarRule[]
  ignored_titles?: string[]
  read_interval_min?: number
}

type RuleKind = NonNullable<CalendarRule['match']>

/** The ways a rule matches an event, with their names. */
export const ruleKinds = (): { kind: RuleKind, label: string }[] => [
  { kind: 'equals', label: t('calendars.rule.kind.equals') },
  { kind: 'contains', label: t('calendars.rule.kind.contains') },
  { kind: 'starts_with', label: t('calendars.rule.kind.startsWith') },
  { kind: 'regex', label: t('calendars.rule.kind.regex') },
  { kind: 'calendar', label: t('calendars.rule.kind.calendar') },
]

const CONDITIONS: Record<RuleKind, (title: string) => string> = {
  equals: title => t('calendars.rule.condition.equals', { title }),
  contains: title => t('calendars.rule.condition.contains', { title }),
  starts_with: title => t('calendars.rule.condition.startsWith', { title }),
  regex: title => t('calendars.rule.condition.regex', { title }),
  calendar: () => t('calendars.rule.kind.calendar'),
}

/** The longest regular expression the server accepts. */
export const MAX_PATTERN_LENGTH = 200

/** A title as rules compare it (core/calendar_source.normalize_title). */
export function normalizeTitle(title: string | null | undefined): string {
  return (title ?? '').normalize('NFKC').toLowerCase().split(/\s+/).filter(Boolean).join(' ')
}

/** What is wrong with a rule before it is sent, or null. */
export function ruleProblem(rule: CalendarRule): string | null {
  const kind = rule.match ?? 'equals'
  if (!rule.day_type) return t('calendars.rule.problem.dayType')
  if (kind === 'calendar') return rule.calendar ? null : t('calendars.rule.problem.calendar')
  if (!(rule.title ?? '').trim()) return t('calendars.rule.problem.title')
  if (kind === 'regex') {
    if ((rule.title ?? '').length > MAX_PATTERN_LENGTH) {
      return t('calendars.rule.problem.tooLong', { n: fmt(MAX_PATTERN_LENGTH) }, MAX_PATTERN_LENGTH)
    }
    try { new RegExp(rule.title ?? '') } catch (e) {
      return t('calendars.rule.problem.regex', { error: (e as Error).message })
    }
  }
  return null
}

/** `Title contains "x"`, `Every event in the calendar`. */
export function ruleCondition(rule: CalendarRule): string {
  const condition = CONDITIONS[rule.match ?? 'equals']
  return condition ? condition(rule.title ?? '') : String(rule.match)
}

/** The simple rule a title suggestion becomes (core/calendar_source.suggested_rule). */
export function ruleFromSuggestion(s: { title: string, calendars: Record<string, number> }, dayType: string): CalendarRule {
  const cals = Object.keys(s.calendars ?? {})
  return { match: 'equals', title: s.title, day_type: dayType, ...(cals.length === 1 ? { calendar: cals[0] } : {}) }
}

/** The rule as config.yaml keeps it: no empty keys, `equals` left out. */
export function cleanRule(rule: CalendarRule): CalendarRule {
  const out: CalendarRule = { day_type: rule.day_type }
  if (rule.match && rule.match !== 'equals') out.match = rule.match
  if (rule.match !== 'calendar' && rule.title) out.title = rule.title
  if (rule.calendar) out.calendar = rule.calendar
  if (rule.car) out.car = rule.car
  return out
}

/** *list* with item *i* moved by *step* (−1 up, +1 down). */
export function moved<T>(list: T[], i: number, step: number): T[] {
  const j = i + step
  if (j < 0 || j >= list.length) return list
  const out = [...list]
  ;[out[i], out[j]] = [out[j], out[i]]
  return out
}
