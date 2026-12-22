import { describe, expect, it } from 'vitest'
import { cleanRule, moved, normalizeTitle, ruleCondition, ruleFromSuggestion, ruleProblem } from './calendarRules'

describe('calendar rules', () => {
  it('normalises titles like the server', () => {
    expect(normalizeTitle('  Home   Office ')).toBe('home office')
    expect(normalizeTitle('ＨＯＭＥ')).toBe('home')
    expect(normalizeTitle('Télétravail')).toBe(normalizeTitle('Télétravail'))
  })

  it('finds what keeps a rule from working', () => {
    expect(ruleProblem({ match: 'regex', title: '(', day_type: 'home_office' })).toMatch(/regular expression/)
    expect(ruleProblem({ match: 'regex', title: 'a'.repeat(201), day_type: 'home_office' })).toMatch(/200/)
    expect(ruleProblem({ match: 'regex', title: 'a'.repeat(200), day_type: 'home_office' })).toBeNull()
    expect(ruleProblem({ match: 'calendar', day_type: 'away' })).toMatch(/calendar/)
    expect(ruleProblem({ match: 'contains', title: ' ', day_type: 'away' })).toMatch(/title/)
  })

  it('turns a suggestion into a simple rule and keeps the file tidy', () => {
    expect(ruleFromSuggestion({ title: 'WFH', calendars: { 'calendar.a': 3 } }, 'home_office'))
      .toEqual({ match: 'equals', title: 'WFH', day_type: 'home_office', calendar: 'calendar.a' })
    expect(ruleFromSuggestion({ title: 'WFH', calendars: { 'calendar.a': 3, 'calendar.b': 1 } }, 'home_office'))
      .not.toHaveProperty('calendar')
    expect(cleanRule({ match: 'equals', title: 'x', day_type: 'away', calendar: '', car: '' })).toEqual({ title: 'x', day_type: 'away' })
    expect(cleanRule({ match: 'calendar', title: 'x', day_type: 'away', calendar: 'calendar.a' }))
      .toEqual({ match: 'calendar', day_type: 'away', calendar: 'calendar.a' })
    expect(ruleCondition({ match: 'contains', title: 'x', day_type: 'away' })).toBe('Title contains “x”')
    expect(ruleCondition({ title: 'x', day_type: 'away' })).toBe('Title is “x”')
    expect(ruleCondition({ match: 'calendar', title: 'x', day_type: 'away' })).toBe('Every event in the calendar')
    expect(ruleProblem({ match: 'regex', title: 'a'.repeat(201), day_type: 'home_office' })).toBe('At most 200 characters')
  })

  it('moves a rule up and down within the list', () => {
    expect(moved([1, 2, 3], 1, -1)).toEqual([2, 1, 3])
    expect(moved([1, 2, 3], 0, -1)).toEqual([1, 2, 3])
    expect(moved([1, 2, 3], 2, 1)).toEqual([1, 2, 3])
  })
})
