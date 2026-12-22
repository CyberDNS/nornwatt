// State of the calendar settings (Settings → Calendars): the calendars Home
// Assistant has, a draft of the `calendars:` section, and saving it, for the
// steps of the page (CalendarsPanel.vue).
import { computed, ref } from 'vue'
import { fetchCalendarSources, fetchCalendarSuggestions, readableError, readCalendars, saveConfigChange } from '../api'
import type { CalendarSourcesResponse, CalendarSuggestion } from '../api'
import { injectConfig } from '../config/useConfig'
import type { CalendarRule, CalendarsSection } from '../lib/calendarRules'
import { cleanRule, normalizeTitle, ruleFromSuggestion } from '../lib/calendarRules'
import { t } from '../i18n'

export function useCalendarSetup() {
  const cfg = injectConfig()
  const info = ref<CalendarSourcesResponse | null>(null)
  const error = ref('')
  const draft = ref<Required<Pick<CalendarsSection, 'sources' | 'rules' | 'ignored_titles'>> & CalendarsSection>(
    { sources: [], rules: [], ignored_titles: [] })
  // What the draft was last loaded from; until the first load the (empty)
  // draft counts as unchanged, so loading always takes the stored setup.
  const saved = ref(JSON.stringify(draft.value))
  let loaded = false
  const busy = ref(false)
  const errors = ref<string[]>([])

  function reset() {
    const stored: CalendarsSection = cfg?.file.value?.sections.calendars ?? {}
    draft.value = {
      ...stored,
      sources: (stored.sources ?? []).map(s => ({ ...s })),
      rules: (stored.rules ?? []).map(r => ({ ...r })),
      ignored_titles: [...(stored.ignored_titles ?? [])],
    }
    saved.value = JSON.stringify(draft.value)
  }
  const dirty = computed(() => JSON.stringify(draft.value) !== saved.value)

  async function load() {
    try {
      // On opening the page read the file again: what another tab or a
      // reload saved since must not be overwritten by an old copy.
      if (cfg && (!loaded || !cfg.file.value)) await cfg.load()
      info.value = await fetchCalendarSources()
      error.value = ''
    } catch (e) {
      error.value = readableError(e)
    }
    // Without the file (not readable) the draft stays empty and unchanged,
    // so it cannot be saved over the stored setup.
    if (cfg?.file.value && (!loaded || !dirty.value)) {
      reset()
      loaded = true
    }
  }

  const calendars = computed(() => info.value?.calendars ?? [])
  const owners = computed(() => info.value?.owners ?? [])
  const cars = computed(() => info.value?.cars ?? [])
  const dayTypes = computed(() => info.value?.day_types ?? [])
  const names = computed<Record<string, string>>(() =>
    Object.fromEntries(calendars.value.map(c => [c.entity, c.name])))
  const dayTypeLabel = (t: string) => dayTypes.value.find(d => d.type === t)?.label ?? t
  const carLabel = (id: string | null | undefined) => cars.value.find(c => c.id === id)?.label ?? id ?? ''
  const ownerLabel = (owner: string | null | undefined) => {
    const key = !owner || owner === 'household' ? 'household' : `person:${owner}`
    return owners.value.find(o => o.owner === key)?.label ?? owner ?? t('calendars.household')
  }

  // Selecting calendars and their owners (the config writes a person's id or `household`).
  const selected = computed(() => new Set(draft.value.sources.map(s => s.entity)))
  function toggle(entity: string, on: boolean) {
    if (on && !selected.value.has(entity)) draft.value.sources.push({ entity, owner: 'household' })
    if (!on) draft.value.sources = draft.value.sources.filter(s => s.entity !== entity)
  }
  function setOwner(entity: string, owner: string) {
    const s = draft.value.sources.find(x => x.entity === entity)
    if (s) s.owner = owner
  }

  // Title suggestions of the selected calendars (read live from Home Assistant).
  const suggestions = ref<CalendarSuggestion[]>([])
  const scanning = ref(false)
  const scanErrors = ref<Record<string, string>>({})
  async function scan(entities?: string[]) {
    scanning.value = true
    try {
      const res = await fetchCalendarSuggestions(entities ?? [...selected.value], true)
      suggestions.value = res.suggestions
      scanErrors.value = res.errors ?? {}
    } catch (e) {
      error.value = readableError(e)
    } finally {
      scanning.value = false
    }
  }
  const ignoredKeys = computed(() => new Set(draft.value.ignored_titles.map(normalizeTitle)))
  /** The rule of the draft a suggestion maps to (index), or -1. */
  function ruleOf(s: CalendarSuggestion): number {
    return draft.value.rules.findIndex(r => (r.match ?? 'equals') === 'equals'
      && normalizeTitle(r.title) === s.key && (!r.calendar || s.calendars[r.calendar]))
  }
  function mapSuggestion(s: CalendarSuggestion, dayType: string | null) {
    draft.value.ignored_titles = draft.value.ignored_titles.filter(t => normalizeTitle(t) !== s.key)
    const i = ruleOf(s)
    if (dayType === null) {
      if (i >= 0) draft.value.rules.splice(i, 1)
      return
    }
    if (dayType === '-') {
      if (i >= 0) draft.value.rules.splice(i, 1)
      draft.value.ignored_titles.push(s.title)
      return
    }
    if (i >= 0) draft.value.rules[i].day_type = dayType
    else draft.value.rules.push(ruleFromSuggestion(s, dayType))
  }
  function suggestionChoice(s: CalendarSuggestion): string {
    if (ignoredKeys.value.has(s.key)) return '-'
    const i = ruleOf(s)
    return i >= 0 ? draft.value.rules[i].day_type : ''
  }

  function setRules(rules: CalendarRule[]) { draft.value.rules = rules }

  async function save() {
    // Without the file there is nothing to save over (the draft is not loaded from it).
    const file = cfg?.file.value
    if (!cfg || !file) return false
    busy.value = true
    errors.value = []
    const value: CalendarsSection = {
      ...draft.value,
      sources: draft.value.sources.map(s => ({ entity: s.entity, owner: s.owner || 'household' })),
      rules: draft.value.rules.map(cleanRule),
    }
    for (const k of ['sources', 'rules', 'ignored_titles'] as const) {
      if (!value[k]?.length) delete value[k]
    }
    const res = await saveConfigChange('section', 'calendars', value, file.revision, false)
    busy.value = false
    if (!res.ok) { errors.value = res.errors; return false }
    await cfg.load()
    reset()
    await load()
    return true
  }

  const reading = ref(false)
  async function readNow() {
    reading.value = true
    try {
      await readCalendars(false)
      await load()
    } catch (e) {
      error.value = readableError(e)
    } finally {
      reading.value = false
    }
  }

  return {
    info, error, draft, dirty, busy, errors, load, reset, save, readNow, reading,
    calendars, owners, cars, dayTypes, names, dayTypeLabel, carLabel, ownerLabel,
    selected, toggle, setOwner,
    suggestions, scanning, scanErrors, scan, mapSuggestion, suggestionChoice, setRules,
  }
}

export type CalendarSetup = ReturnType<typeof useCalendarSetup>
