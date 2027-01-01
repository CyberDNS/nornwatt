import type { RouteRecordRaw } from 'vue-router'
import { createRouter, createWebHashHistory } from 'vue-router'
import { embedFromSearch, isOn, rememberPage } from '../deeplink'
import { t } from '../i18n'
import { learnedRedirect } from '../lib/deviceDetails'

declare module 'vue-router' {
  interface RouteMeta {
    /** Page title in the header, in the language shown (called when it is shown);
     *  pages with a dynamic title set it themselves (usePageTitle). */
    title?: () => string
    /** The sidebar item (nav.ts) this page belongs to. */
    nav?: string
    /** Shows savings figures: the comparison profile selector goes in its header. */
    profile?: boolean
  }
}

const routes: RouteRecordRaw[] = [
  { path: '/', component: () => import('../views/HomeView.vue'), meta: { profile: true, title: () => t('nav.items.home'), nav: 'home' } },
  { path: '/plan', component: () => import('../views/PlanView.vue'), meta: { title: () => t('nav.items.plan'), nav: 'plan' } },
  { path: '/cars', component: () => import('../views/CarsView.vue'), meta: { title: () => t('nav.items.cars'), nav: 'cars' } },
  { path: '/cars/:vehicle', component: () => import('../views/CarView.vue'), meta: { profile: true, nav: 'cars' } },
  { path: '/devices', component: () => import('../views/DevicesView.vue'), meta: { title: () => t('nav.items.devices'), nav: 'devices' } },
  { path: '/devices/:id', component: () => import('../views/DeviceView.vue'), meta: { profile: true, nav: 'devices' } },
  { path: '/batteries', component: () => import('../views/BatteriesView.vue'), meta: { profile: true, title: () => t('nav.items.batteries'), nav: 'batteries' } },
  { path: '/heating', component: () => import('../views/HeatingView.vue'), meta: { profile: true, title: () => t('nav.items.heating'), nav: 'heating' } },
  { path: '/appliances', component: () => import('../views/AppliancesView.vue'), meta: { profile: true, title: () => t('nav.items.appliances'), nav: 'appliances' } },
  { path: '/savings', component: () => import('../views/SavingsView.vue'), meta: { profile: true, title: () => t('nav.items.savings'), nav: 'savings' } },
  { path: '/calendar', component: () => import('../views/CalendarView.vue'), meta: { title: () => t('nav.items.calendar'), nav: 'calendar' } },
  { path: '/learning', component: () => import('../views/LearningView.vue'), meta: { title: () => t('nav.items.learning'), nav: 'learning' } },
  { path: '/learning/prices/:id', component: () => import('../views/PriceLearningView.vue'), meta: { title: () => t('nav.pages.priceLearning'), nav: 'learning' } },
  // A device's or car's details: its title is the device's name (usePageTitle).
  { path: '/learning/devices/:id', component: () => import('../views/DeviceDetailsView.vue'), meta: { nav: 'learning' } },
  { path: '/alerts', component: () => import('../views/AlertsView.vue'), meta: { title: () => t('nav.items.alerts'), nav: 'alerts' } },
  { path: '/support', component: () => import('../views/SupportView.vue'), meta: { title: () => t('nav.items.support'), nav: 'support' } },
  {
    path: '/settings',
    component: () => import('../views/SettingsView.vue'),
    meta: { nav: 'settings' },
    children: [
      { path: '', component: () => import('../views/SettingsIndex.vue'), meta: { title: () => t('nav.items.settings') } },
      // Pages from before the groups (bookmarks, links in old notifications).
      { path: 'system', redirect: '/settings/planning' },
      { path: ':page', component: () => import('../views/SettingsPageView.vue') },
    ],
  },

  // Links from before the sidebar (bookmarks, iframes in Home Assistant dashboards).
  { path: '/plan/:vehicle', redirect: to => ({ path: `/cars/${encodeURIComponent(String(to.params.vehicle))}`, query: to.query }) },
  { path: '/config', redirect: '/settings' },
  { path: '/config/:page', redirect: to => ({ path: `/settings/${String(to.params.page)}`, query: to.query }) },
  { path: '/loads', redirect: '/heating' },
  // History moved into the device pages.
  { path: '/history', redirect: '/devices' },
  { path: '/:rest(.*)*', redirect: '/' },
]

// A factory: the history reads the URL when it is created, which has to happen
// after applyInitialRoute() (main.ts).
export function createAppRouter() {
  const router = createRouter({
    history: createWebHashHistory(),
    routes,
    scrollBehavior(to, from, saved) {
      if (saved) return saved
      // A section of a page (…#learned) is scrolled to by the page once it has its data.
      if (to.hash) return undefined
      // The same page under another section name keeps its place.
      return to.path === from.path ? undefined : { top: 0 }
    },
  })

  router.beforeEach((to) => {
    // #/plan?vehicle=<vehicle> used to show one car.
    if (to.path === '/plan' && to.query.vehicle) {
      const { vehicle, ...query } = to.query
      return { path: `/cars/${encodeURIComponent(String(vehicle))}`, query }
    }
    // The learned section of a device page moved to the device's details page.
    const details = learnedRedirect(to.path, to.hash)
    if (details) return { path: details, query: to.query }
    return true
  })

  // Remember the page used last for hosts that cannot deep-link (see deeplink.ts).
  // Embedded views are one-off windows into the app and never change it.
  router.afterEach((to) => {
    if (!embedFromSearch && !isOn(to.query.embed)) rememberPage(to.path)
  })

  return router
}
