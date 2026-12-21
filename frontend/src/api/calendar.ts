// Day types (core/day_types) and the Home Assistant calendars they come from.
import type { CalendarRule } from '../lib/calendarRules'
import type { HolidayPlaces } from '../lib/holidayPlace'
import type { CalendarResponse, CalendarSourcesResponse, Ok } from './types'
import { call, json } from './client'

/** Every person, the household and every car, by date. */
export const fetchCalendar = (start: string, end: string) =>
  call<CalendarResponse>(`/api/calendar?start=${start}&end=${end}`)
/** Set a day type from start to end (both included); dayType null removes it. */
export const setDayType = (owner: string, start: string, end: string, dayType: string | null) =>
  call<Ok>('/api/calendar', json('PUT', { owner, start, end, day_type: dayType }))
/** The car one person's or the household's day applies to (null: the calendar's). */
export const setDayCar = (owner: string, date: string, car: string | null) =>
  call<Ok>('/api/calendar/car', json('PUT', { owner, date, car }))

// Day types from Home Assistant calendars (server/calendars.py): setup help.
export const fetchCalendarSources = () => call<CalendarSourcesResponse>('/api/calendar/sources')
/** A title seen in the calendars, as the setup page suggests it for a rule. */
export interface CalendarSuggestion {
  title: string
  /** The title as rules compare it (lib/calendarRules normalizeTitle). */
  key: string
  /** How often it occurs. */
  count: number
  /** Calendar entity → how often there. */
  calendars: Record<string, number>
  /** It is on the list of titles that mean nothing. */
  ignored?: boolean
}
export const fetchCalendarSuggestions = (calendars: string[] | null | undefined, includeIgnored = false) =>
  call<{ suggestions: CalendarSuggestion[], errors?: Record<string, string>, calendars: string[], events: number }>(
    `/api/calendar/suggestions?include_ignored=${includeIgnored}`
    + (calendars?.length ? `&calendars=${encodeURIComponent(calendars.join(','))}` : ''))
/** The events a rule would match; `problem`: why the rule cannot work. */
export interface CalendarRulePreview {
  problem: string | null
  matches: { date: string, end: string, calendar: string, title: string, start?: string | null }[]
  errors: Record<string, string>
  from?: string
  to?: string
}
export const previewCalendarRule = (rule: CalendarRule, calendars: string[]) =>
  call<CalendarRulePreview>('/api/calendar/preview', json('POST', { rule, calendars }))
export const readCalendars = (full = false) =>
  call<Record<string, unknown>>(`/api/calendar/read?full=${full}`, { method: 'POST' })

// Public holidays by name (core/public_holidays): the countries and their
// regions, and the next holidays of a choice before it is saved.
export const fetchHolidayPlaces = (lang: string) =>
  call<HolidayPlaces>(`/api/calendar/holiday-places?lang=${encodeURIComponent(lang)}`)
/** The next holidays of a choice, and what is wrong with it. */
export interface HolidayPreview {
  holidays: { date: string, name: string }[]
  problem?: string | null
  country_name?: string | null
  region_name?: string | null
  /** The region's code where the list knows it under another spelling. */
  region_code?: string | null
}
export const fetchHolidayPreview = (country: string, region: string | null | undefined, lang: string) =>
  call<HolidayPreview>(
    '/api/calendar/holiday-preview?' + new URLSearchParams(
      Object.entries({ country, region, lang }).filter((e): e is [string, string] => !!e[1])))
