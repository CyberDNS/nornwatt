import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n } from '@/i18n'
import type { OnlineService } from '../api/onlineServices'
import OnlineServicesPanel from './OnlineServicesPanel.vue'

let services: OnlineService[] = []
let failure: Error | null = null
vi.mock('../api', () => ({
  fetchOnlineServices: async () => { if (failure) throw failure; return { services } },
  readableError: (e: unknown) => (e instanceof Error ? e.message : String(e)),
}))

const entsoe: OnlineService = {
  id: 'entsoe', name: 'ENTSO-E Transparency Platform', url: 'https://transparency.entsoe.eu',
  last_contact: null,
  uses: [{
    purpose: 'spot_prices', setting: { kind: 'tariff', id: 'household', label: 'household', via: null },
    sends: [{ what: 'zone', values: { zone: 'DE-LU', code: '10Y1001A1001A82H' } }, { what: 'token', values: {} }],
    often: { kind: 'prices', minutes: 60 },
  }],
}
const solar = (contact: OnlineService['last_contact']): OnlineService => ({
  id: 'forecast_solar', name: 'Forecast.Solar', url: 'https://forecast.solar', last_contact: contact,
  uses: [{
    purpose: 'pv_forecast', setting: { kind: 'forecast', id: 'pv', label: 'pv', via: 'fallback' },
    sends: [{ what: 'location', values: { latitude: '52.5176', longitude: '13.4' } },
            { what: 'plane', values: { tilt: '20', azimuth: '-90', kwp: '7.4' } }],
    often: { kind: 'every_plane', minutes: 60 },
  }],
})

async function mounted() {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:any(.*)*', component: { render: () => null } }] })
  router.push('/settings/online-services')
  await router.isReady()
  const el = document.createElement('div')
  document.body.appendChild(el)
  const app = createApp({ render: () => h(OnlineServicesPanel) })
  app.use(router)
  app.use(i18n)
  app.mount(el)
  for (let i = 0; i < 4; i++) await nextTick()
  await new Promise(r => setTimeout(r, 0))
  await nextTick()
  return { el, unmount: () => { app.unmount(); el.remove() } }
}
const q = (el: ParentNode, id: string) => el.querySelector(`[data-testid="${id}"]`) as HTMLElement | null

afterEach(() => { services = []; failure = null })

describe('OnlineServicesPanel', () => {
  it('shows one card per service with what it is for, what it receives, how often and the link to its setting', async () => {
    services = [entsoe, solar(null)]
    const { el, unmount } = await mounted()
    expect(q(el, 'answer-line')!.textContent).toContain('Nornwatt contacts 2 online services')
    const card = q(el, 'online-entsoe')!
    const link = card.querySelector('h2 a') as HTMLAnchorElement
    expect(link.href).toBe('https://transparency.entsoe.eu/')
    expect(link.textContent).toContain('ENTSO-E Transparency Platform')
    expect(card.textContent).toContain('day-ahead spot prices of your bidding zone')
    expect(card.textContent).toContain('Bidding zone DE-LU (sent as its code 10Y1001A1001A82H)')
    expect(card.textContent).toContain('Your access token (not shown here)')
    expect(card.textContent).toContain('Every 1 h, more often')
    const setting = card.querySelector('.online-setting') as HTMLAnchorElement
    expect(setting.getAttribute('href')).toBe('/settings/tariffs?entry=household')
    const pv = q(el, 'online-forecast_solar')!
    expect(pv.textContent).toContain('Location 52.5176, 13.4')
    expect(pv.textContent).toContain('Roof plane: tilt 20°, direction -90°, 7.4 kWp')
    expect(pv.textContent).toContain('Forecast pv, as its fallback forecast')
    expect(q(pv, 'online-contact')!.textContent).toContain('Not contacted since Nornwatt started')
    unmount()
  })

  it('says in one sentence when no online service is used', async () => {
    const { el, unmount } = await mounted()
    expect(q(el, 'answer-line')!.textContent).toContain('Nornwatt contacts no online service')
    expect(el.querySelectorAll('[data-testid="online-use"]').length).toBe(0)
    unmount()
  })

  it('says in plain words that the last contact failed', async () => {
    services = [solar({ at: new Date().toISOString(), ok: false, problem: 'unreachable', status: null })]
    const { el, unmount } = await mounted()
    const state = q(el, 'online-contact')!
    expect(state.textContent).toMatch(/failed: no answer/)
    expect(state.className).toContain('is-down')
    unmount()
  })

  it('names a refused access and a working contact', async () => {
    services = [{ ...entsoe, last_contact: { at: new Date().toISOString(), ok: false, problem: 'refused', status: 401 } },
                solar({ at: new Date().toISOString(), ok: true, problem: null, status: 200 })]
    const { el, unmount } = await mounted()
    expect(q(q(el, 'online-entsoe')!, 'online-contact')!.textContent).toContain('access refused (error 401)')
    expect(q(q(el, 'online-forecast_solar')!, 'online-contact')!.textContent).toContain('worked')
    unmount()
  })

  it('says why the list is missing when it cannot be loaded', async () => {
    failure = new Error('HTTP 500')
    const { el, unmount } = await mounted()
    expect(el.textContent).toContain('The list could not be loaded: HTTP 500')
    unmount()
  })
})
