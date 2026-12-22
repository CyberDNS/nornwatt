// The categories of the Settings area.  `sections` are config.yaml sections
// shown as forms; `panel` picks a dedicated editor.
import type { Component } from 'vue'
import { ArchiveRestore, BellRing, Cable, CalendarDays, CloudSun, Cpu, FileCode, Globe, KeyRound, Palette, PiggyBank, PlugZap, ReceiptEuro, SwatchBook, Users } from '@lucide/vue'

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
  { id: 'devices', title: 'Devices', icon: PlugZap, tone: 'bg-emerald-600', panel: 'devices',
    description: 'Meters, PV, batteries, cars, chargers and loads, and how they are connected' },
  { id: 'tariffs', title: 'Tariffs', icon: ReceiptEuro, tone: 'bg-amber-600', panel: 'collection',
    description: 'What electricity costs to import and what export pays' },
  { id: 'forecasts', title: 'Forecasts', icon: CloudSun, tone: 'bg-sky-600', panel: 'collection',
    description: 'Where PV production and consumption forecasts come from' },
  { id: 'people', title: 'People', icon: Users, tone: 'bg-indigo-600', panel: 'sections',
    sections: ['household'],
    description: 'Who lives here: working weekdays, public holidays and cars of each person' },
  { id: 'calendars', title: 'Calendars', icon: CalendarDays, tone: 'bg-blue-600', panel: 'calendars',
    description: 'Home Assistant calendars that set the day types: home office, leave, journeys' },
  { id: 'region', title: 'Region & language', icon: Globe, tone: 'bg-cyan-600', panel: 'sections',
    sections: ['regional'],
    description: 'Time zone, currency, units, language and country; by default those of Home Assistant' },
  { id: 'connections', title: 'Connections', icon: Cable, tone: 'bg-violet-600', panel: 'sections',
    sections: ['backends'],
    description: 'Home Assistant, MQTT and other systems the devices are reached through' },
  { id: 'alerts', title: 'Alerts', icon: BellRing, tone: 'bg-red-600', panel: 'sections',
    sections: ['alerts'],
    description: 'Which problems raise an alert, and where it is sent: Home Assistant, a phone' },
  { id: 'system', title: 'System', icon: Cpu, tone: 'bg-slate-600', panel: 'sections',
    sections: ['optimizer', 'controller', 'energy_dashboard', 'server', 'logging'],
    description: 'Optimizer, control loop and dry run, web server and logging' },
  { id: 'comparison-profiles', title: 'Comparison profiles', icon: PiggyBank, tone: 'bg-lime-600', panel: 'profiles',
    description: 'The houses without Nornwatt the savings are compared with: the built-in levels and your own' },
  { id: 'secrets', title: 'Secrets', icon: KeyRound, tone: 'bg-rose-600', panel: 'secrets',
    description: 'Passwords and tokens kept in secrets.yaml' },
  { id: 'file', title: 'config.yaml', icon: FileCode, tone: 'bg-zinc-600', panel: 'text',
    description: 'The whole configuration as text, for what the other pages do not cover' },
  { id: 'colours', title: 'Colours', icon: SwatchBook, tone: 'bg-fuchsia-600', panel: 'sections',
    sections: ['appearance'],
    description: 'The colour of Solar, Batteries, Cars and the other groups, the same on every display' },
  { id: 'interface', title: 'User interface', icon: Palette, tone: 'bg-orange-500', panel: 'interface',
    local: true,
    description: 'Theme and how the app behaves inside Home Assistant, for this device' },
  { id: 'backup', title: 'Backup & move', icon: ArchiveRestore, tone: 'bg-teal-600', panel: 'backup',
    description: 'Export this installation, or import one from another add-on channel or machine' },
]

export function settingsPage(id: string | undefined): SettingsPage | undefined {
  return SETTINGS_PAGES.find(p => p.id === id)
}
