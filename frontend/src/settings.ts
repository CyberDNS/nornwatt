// The categories of the Settings area.  `sections` are config.yaml sections
// shown as forms; `panel` picks a dedicated editor.  Title and description
// are read from the catalogue each time they are shown.
import type { Component } from 'vue'
import { ArchiveRestore, BellRing, Cable, CalendarDays, CloudSun, Cpu, FileCode, Globe, KeyRound, Palette, PiggyBank, PlugZap, Receipt, SwatchBook, Users } from '@lucide/vue'
import { t } from './i18n'

export interface SettingsPage {
  id: string
  title: string
  description: string
  icon: Component
  /** Tailwind classes of the icon tile. */
  tone: string
  panel: 'devices' | 'collection' | 'sections' | 'secrets' | 'interface' | 'text' | 'backup' | 'profiles' | 'calendars'
  sections?: string[]
  /** Stored in this browser rather than in config.yaml. */
  local?: boolean
}

export const SETTINGS_PAGES: SettingsPage[] = [
  { id: 'devices', get title() { return t('nav.settings.devices.title') }, icon: PlugZap, tone: 'bg-emerald-600', panel: 'devices',
    get description() { return t('nav.settings.devices.description') } },
  { id: 'tariffs', get title() { return t('nav.settings.tariffs.title') }, icon: Receipt, tone: 'bg-amber-600', panel: 'collection',
    get description() { return t('nav.settings.tariffs.description') } },
  { id: 'forecasts', get title() { return t('nav.settings.forecasts.title') }, icon: CloudSun, tone: 'bg-sky-600', panel: 'collection',
    get description() { return t('nav.settings.forecasts.description') } },
  { id: 'people', get title() { return t('nav.settings.people.title') }, icon: Users, tone: 'bg-indigo-600', panel: 'sections',
    sections: ['household'],
    get description() { return t('nav.settings.people.description') } },
  { id: 'calendars', get title() { return t('nav.settings.calendars.title') }, icon: CalendarDays, tone: 'bg-blue-600', panel: 'calendars',
    get description() { return t('nav.settings.calendars.description') } },
  { id: 'region', get title() { return t('nav.settings.region.title') }, icon: Globe, tone: 'bg-cyan-600', panel: 'sections',
    sections: ['regional'],
    get description() { return t('nav.settings.region.description') } },
  { id: 'connections', get title() { return t('nav.settings.connections.title') }, icon: Cable, tone: 'bg-violet-600', panel: 'sections',
    sections: ['backends'],
    get description() { return t('nav.settings.connections.description') } },
  { id: 'alerts', get title() { return t('nav.settings.alerts.title') }, icon: BellRing, tone: 'bg-red-600', panel: 'sections',
    sections: ['alerts'],
    get description() { return t('nav.settings.alerts.description') } },
  { id: 'system', get title() { return t('nav.settings.system.title') }, icon: Cpu, tone: 'bg-slate-600', panel: 'sections',
    sections: ['optimizer', 'controller', 'energy_dashboard', 'server', 'logging'],
    get description() { return t('nav.settings.system.description') } },
  { id: 'comparison-profiles', get title() { return t('nav.settings.comparisonProfiles.title') }, icon: PiggyBank, tone: 'bg-lime-600', panel: 'profiles',
    get description() { return t('nav.settings.comparisonProfiles.description') } },
  { id: 'secrets', get title() { return t('nav.settings.secrets.title') }, icon: KeyRound, tone: 'bg-rose-600', panel: 'secrets',
    get description() { return t('nav.settings.secrets.description') } },
  { id: 'file', get title() { return t('nav.settings.file.title') }, icon: FileCode, tone: 'bg-zinc-600', panel: 'text',
    get description() { return t('nav.settings.file.description') } },
  { id: 'colours', get title() { return t('nav.settings.colours.title') }, icon: SwatchBook, tone: 'bg-fuchsia-600', panel: 'sections',
    sections: ['appearance'],
    get description() { return t('nav.settings.colours.description') } },
  { id: 'interface', get title() { return t('nav.settings.interface.title') }, icon: Palette, tone: 'bg-orange-500', panel: 'interface',
    local: true,
    get description() { return t('nav.settings.interface.description') } },
  { id: 'backup', get title() { return t('nav.settings.backup.title') }, icon: ArchiveRestore, tone: 'bg-teal-600', panel: 'backup',
    get description() { return t('nav.settings.backup.description') } },
]

export function settingsPage(id: string | undefined): SettingsPage | undefined {
  return SETTINGS_PAGES.find(p => p.id === id)
}
