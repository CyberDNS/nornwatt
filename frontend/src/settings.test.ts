import { describe, expect, it } from 'vitest'
import { SETTINGS_PAGES, settingsEntry, settingsGroups, settingsPage, settingsTabs } from './settings'

describe('settings pages', () => {
  it('reaches every page from the list, as an entry or a tab of one', () => {
    const listed = settingsGroups().flatMap(g => g.pages)
    for (const page of SETTINGS_PAGES) {
      expect(listed).toContain(settingsEntry(page.parent ? settingsPage(page.parent)! : page))
      expect(page.tabOf ? settingsTabs(page) : [page]).toContain(page)
    }
  })
  it('has a text for every page and group', () => {
    for (const p of SETTINGS_PAGES) {
      for (const text of [p.title, p.description, p.tab]) expect(text).not.toMatch(/^nav\./)
    }
    for (const g of settingsGroups()) expect(g.title).not.toMatch(/^nav\./)
  })
  it('shows the same tabs on each page of an entry, and none on a page on its own', () => {
    expect(settingsTabs(settingsPage('calendars')!).map(p => p.id)).toEqual(['people', 'calendars'])
    expect(settingsTabs(settingsPage('people')!).map(p => p.id)).toEqual(['people', 'calendars'])
    expect(settingsTabs(settingsPage('alerts')!)).toEqual([])
  })
})
