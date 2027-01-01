// The pages of the Settings area, in groups.  `sections` are config.yaml
// sections shown as forms; `panel` picks a dedicated editor.  Pages that belong
// together are tabs of one entry of the settings list.  Title and description
// are read from the catalogue each time they are shown.
import type { Component } from 'vue'
import { ArchiveRestore, BellRing, Cable, CloudSun, Earth, FileCode, Globe, KeyRound, MonitorCog, PiggyBank, PlugZap, Receipt, Server, SlidersHorizontal, SwatchBook, Users } from '@lucide/vue'
import { t } from './i18n'

export type SettingsGroupId = 'home' | 'notifications' | 'display' | 'connections' | 'expert'

export interface SettingsPage {
  id: string
  group: SettingsGroupId
  title: string
  description: string
  icon: Component
  /** Tailwind classes of the icon tile. */
  tone: string
  panel: 'devices' | 'collection' | 'sections' | 'connections' | 'secrets' | 'interface' | 'text' | 'backup' | 'online' | 'profiles' | 'calendars' | 'dashboard'
  sections?: string[]
  /** The page whose entry in the settings list this page is a tab of. */
  tabOf?: string
  /** The page this one is opened from (it is not in the settings list). */
  parent?: string
  /** The name on the tab, where it differs from the title. */
  tab?: string
}

// A page with its texts at nav.settings.<key>.
type Definition = Omit<SettingsPage, 'title' | 'description' | 'tab'> & { key?: string, hasTab?: boolean }
function page({ key, hasTab, ...rest }: Definition): SettingsPage {
  const at = `nav.settings.${key ?? rest.id}`
  return {
    ...rest,
    get title() { return t(`${at}.title`) },
    get description() { return t(`${at}.description`) },
    get tab() { return hasTab ? t(`${at}.tab`) : t(`${at}.title`) },
  }
}

export const SETTINGS_PAGES: SettingsPage[] = [
  page({ id: 'devices', group: 'home', icon: PlugZap, tone: 'bg-emerald-600', panel: 'devices' }),
  page({ id: 'energy-dashboard', key: 'energyDashboard', group: 'home', icon: PlugZap, tone: 'bg-emerald-600', panel: 'dashboard', parent: 'devices' }),
  page({ id: 'tariffs', group: 'home', icon: Receipt, tone: 'bg-amber-600', panel: 'collection' }),
  page({ id: 'forecasts', group: 'home', icon: CloudSun, tone: 'bg-sky-600', panel: 'collection' }),
  page({ id: 'people', group: 'home', icon: Users, tone: 'bg-indigo-600', panel: 'sections', sections: ['household'], hasTab: true }),
  page({ id: 'calendars', group: 'home', icon: Users, tone: 'bg-indigo-600', panel: 'calendars', tabOf: 'people' }),

  page({ id: 'alerts', group: 'notifications', icon: BellRing, tone: 'bg-red-600', panel: 'sections', sections: ['alerts'] }),

  page({ id: 'region', group: 'display', icon: Globe, tone: 'bg-cyan-600', panel: 'sections', sections: ['regional'] }),
  page({ id: 'colours', group: 'display', icon: SwatchBook, tone: 'bg-fuchsia-600', panel: 'sections', sections: ['appearance'] }),
  page({ id: 'interface', group: 'display', icon: MonitorCog, tone: 'bg-orange-500', panel: 'interface' }),

  page({ id: 'connections', group: 'connections', icon: Cable, tone: 'bg-violet-600', panel: 'connections' }),
  page({ id: 'backup', group: 'connections', icon: ArchiveRestore, tone: 'bg-teal-600', panel: 'backup' }),
  page({ id: 'online-services', key: 'onlineServices', group: 'connections', icon: Earth, tone: 'bg-sky-700', panel: 'online' }),

  page({ id: 'planning', group: 'expert', icon: SlidersHorizontal, tone: 'bg-slate-600', panel: 'sections', sections: ['optimizer'], hasTab: true }),
  page({ id: 'control', group: 'expert', icon: SlidersHorizontal, tone: 'bg-slate-600', panel: 'sections', sections: ['controller'], tabOf: 'planning' }),
  page({ id: 'comparison-profiles', key: 'comparisonProfiles', group: 'expert', icon: PiggyBank, tone: 'bg-lime-600', panel: 'profiles' }),
  page({ id: 'secrets', group: 'expert', icon: KeyRound, tone: 'bg-rose-600', panel: 'secrets' }),
  page({ id: 'server', group: 'expert', icon: Server, tone: 'bg-stone-600', panel: 'sections', sections: ['server', 'logging'] }),
  page({ id: 'file', group: 'expert', icon: FileCode, tone: 'bg-zinc-600', panel: 'text' }),
]

export interface SettingsGroup { id: SettingsGroupId, title: string, pages: SettingsPage[] }

const GROUPS: SettingsGroupId[] = ['home', 'notifications', 'display', 'connections', 'expert']

/** The settings list: each group with its entries (a page with tabs is one entry). */
export function settingsGroups(): SettingsGroup[] {
  return GROUPS.map(id => ({
    id,
    title: t(`nav.settings.groups.${id}`),
    pages: SETTINGS_PAGES.filter(p => p.group === id && !p.tabOf && !p.parent),
  }))
}

export function settingsPage(id: string | undefined): SettingsPage | undefined {
  return SETTINGS_PAGES.find(p => p.id === id)
}

/** The page of the settings list that *page* belongs to: itself, or the one it is a tab of. */
export function settingsEntry(page: SettingsPage): SettingsPage {
  return settingsPage(page.tabOf) ?? page
}

/** The tabs *page* is shown with; empty for a page on its own. */
export function settingsTabs(page: SettingsPage): SettingsPage[] {
  const entry = settingsEntry(page)
  const tabs = SETTINGS_PAGES.filter(p => p === entry || p.tabOf === entry.id)
  return tabs.length > 1 ? tabs : []
}
