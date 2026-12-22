// The navigation of the app: one registry for the sidebar, page titles and
// breadcrumbs.  The house as a whole first (in the order of time: Home is
// now, Plan the future, Savings and Learning the past), then the devices.
// Now / Future / Past are the sections of a device page, not of the menu.  To
// add a page, add its route (router/index.ts) and an item here; `when` hides
// an item while the house has nothing to show there.
import type { Component } from 'vue'
import {
  BatteryMedium, Bell, BrainCircuit, CalendarClock, CalendarDays, Car, Heater, House, LayoutGrid, LifeBuoy, PiggyBank, Plug, Settings,
} from '@lucide/vue'
import { t } from './i18n'

export interface NavContext {
  /** Device categories present in the live status ("battery", "charger", …). */
  categories: Set<string>
  /** What the devices are for ("heating_cooling", "appliance", …). */
  purposes: Set<string>
  vehicleCount: number
}

export interface NavItem {
  id: string
  /** In the language shown, read each time it is shown. */
  title: string
  to: string
  icon: Component
  when?: (ctx: NavContext) => boolean
}

export interface NavGroup {
  id: string
  title: string
  items: NavItem[]
}

export const NAV_GROUPS: NavGroup[] = [
  {
    id: 'overview',
    get title() { return t('nav.groups.overview') },
    items: [
      { id: 'home', get title() { return t('nav.items.home') }, to: '/', icon: House },
      { id: 'plan', get title() { return t('nav.items.plan') }, to: '/plan', icon: CalendarClock },
      { id: 'calendar', get title() { return t('nav.items.calendar') }, to: '/calendar', icon: CalendarDays },
      { id: 'savings', get title() { return t('nav.items.savings') }, to: '/savings', icon: PiggyBank },
      { id: 'learning', get title() { return t('nav.items.learning') }, to: '/learning', icon: BrainCircuit },
    ],
  },
  {
    id: 'devices',
    get title() { return t('nav.groups.devices') },
    items: [
      { id: 'cars', get title() { return t('nav.items.cars') }, to: '/cars', icon: Car,
        when: ctx => ctx.vehicleCount > 0 || ctx.categories.has('charger') },
      { id: 'batteries', get title() { return t('nav.items.batteries') }, to: '/batteries', icon: BatteryMedium,
        when: ctx => ctx.categories.has('battery') },
      { id: 'heating', get title() { return t('nav.items.heating') }, to: '/heating', icon: Heater,
        when: ctx => ctx.purposes.has('heating_cooling') },
      { id: 'appliances', get title() { return t('nav.items.appliances') }, to: '/appliances', icon: Plug,
        when: ctx => ctx.purposes.has('appliance') },
      { id: 'devices', get title() { return t('nav.items.devices') }, to: '/devices', icon: LayoutGrid },
    ],
  },
  {
    id: 'system',
    get title() { return t('nav.groups.system') },
    items: [
      { id: 'alerts', get title() { return t('nav.items.alerts') }, to: '/alerts', icon: Bell },
      { id: 'settings', get title() { return t('nav.items.settings') }, to: '/settings', icon: Settings },
      { id: 'support', get title() { return t('nav.items.support') }, to: '/support', icon: LifeBuoy },
    ],
  },
]

/** The groups with the items that apply to this house; empty groups drop out. */
export function visibleNav(ctx: NavContext): NavGroup[] {
  return NAV_GROUPS
    .map(group => ({ id: group.id, get title() { return group.title }, items: group.items.filter(item => !item.when || item.when(ctx)) }))
    .filter(group => group.items.length > 0)
}

export function navItem(id: string): NavItem | undefined {
  for (const group of NAV_GROUPS) {
    const item = group.items.find(i => i.id === id)
    if (item) return item
  }
  return undefined
}
