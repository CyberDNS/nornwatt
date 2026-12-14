import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { carNow, guestNow } from '../lib/deviceNow'
import CarRow from './CarRow.vue'
import GuestCard from './GuestCard.vue'

const startForceCharge = vi.fn(async () => ({}))
const stopForceCharge = vi.fn(async () => ({}))
const selectEvCharger = vi.fn(async () => ({}))
const setGuestMode = vi.fn(async () => ({}))
vi.mock('../api.js', () => ({
  startForceCharge: (...a: unknown[]) => startForceCharge(...(a as [])),
  stopForceCharge: (...a: unknown[]) => stopForceCharge(...(a as [])),
  selectEvCharger: (...a: unknown[]) => selectEvCharger(...(a as [])),
  setGuestMode: (...a: unknown[]) => setGuestMode(...(a as [])),
}))

/* eslint-disable @typescript-eslint/no-explicit-any */
const CHARGERS = [{ charger_id: 'cp', label: 'Wallbox', session: null, next_vehicle: null, power_w: 0, guest_mode: 'pv_only' }]
const CAR = {
  vehicle_id: 'car', label: 'Family car', connected: true, charger_id: 'cp', charger_label: 'Wallbox', power_w: 7400,
  soc_pct: 55, charge_limit_soc_pct: 80, disabled: false, force_charge: null,
  charger_status: { charger_id: 'cp', state: 'plugged' },
}

async function mount(component: any, props: Record<string, unknown>) {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:p(.*)*', component: { render: () => null } }] })
  const refresh = vi.fn()
  const app = createApp({ render: () => h(component, { ...props, onRefresh: refresh }) })
  app.use(router)
  app.mount(el)
  await router.isReady()
  await nextTick()
  return { el, refresh, unmount: () => { app.unmount(); el.remove() } }
}
const q = (el: Element, id: string) => el.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
const flush = async () => { for (let i = 0; i < 4; i++) await nextTick(); await new Promise(r => setTimeout(r, 0)) }
const carRow = (ev: any) => mount(CarRow, { ev, row: carNow(ev), to: '/cars/car', chargers: CHARGERS })

afterEach(() => { vi.clearAllMocks(); document.body.innerHTML = '' })

describe('CarRow', () => {
  it('is the car as on Home, its name a link to its page, with its charger and Charge now', async () => {
    const { el, unmount } = await carRow(CAR)
    const row = q(el, 'device-now-car')!
    expect(row.tagName).toBe('A')
    expect(row.getAttribute('href')).toBe('/cars/car')
    expect([...row.querySelectorAll('.now-badge')].map(b => b.textContent)).toEqual(['Charging', 'Wallbox'])
    // The controls are not inside the link.
    expect(row.querySelector('select, button')).toBeNull()
    const select = el.querySelector('select') as HTMLSelectElement
    expect(select.value).toBe('cp')
    expect(el.querySelector('.ev-charger-note')?.textContent).toBe('plugged in')
    expect((q(el, 'charge-now-open') as HTMLButtonElement).disabled).toBe(false)
    expect(q(el, 'charge-now-why')).toBeNull()
    unmount()
  })

  it('choosing a charger selects it for this car', async () => {
    const { el, refresh, unmount } = await carRow(CAR)
    const select = el.querySelector('select') as HTMLSelectElement
    select.value = 'none'
    select.dispatchEvent(new Event('change'))
    await flush()
    expect(selectEvCharger).toHaveBeenCalledWith('car', 'none')
    expect(refresh).toHaveBeenCalled()
    unmount()
  })

  it('asks for the target first, the charge limit by default, then charges now', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout'] })
    const { el, refresh, unmount } = await carRow(CAR)
    q(el, 'charge-now-open')!.click()
    await nextTick()
    expect((q(el, 'charge-now-soc') as HTMLInputElement).value).toBe('80')
    q(el, 'charge-now-start')!.click()
    await vi.runAllTimersAsync()
    expect(startForceCharge).toHaveBeenCalledWith('car', 80)
    expect(refresh).toHaveBeenCalledTimes(2)   // at once and shortly after
    vi.useRealTimers()
    unmount()
  })

  it('cannot charge now without a car plugged in, or at a disabled charger, and says why', async () => {
    for (const [ev, why] of [[{ ...CAR, connected: false, power_w: 0 }, 'Plug the car in to charge now'],
      [{ ...CAR, disabled: true }, 'The charger is disabled']] as const) {
      const { el, unmount } = await carRow(ev)
      expect((q(el, 'charge-now-open') as HTMLButtonElement).disabled).toBe(true)
      expect(q(el, 'charge-now-why')?.textContent).toBe(why)
      unmount()
    }
  })

  it('while charging now says so and offers Stop', async () => {
    const { el, unmount } = await carRow({ ...CAR, force_charge: { target_soc_pct: 90 } })
    expect(q(el, 'device-now-car')!.textContent).toContain('charging now to 90 %')
    expect(q(el, 'charge-now-open')).toBeNull()
    q(el, 'charge-now-stop')!.click()
    await flush()
    expect(stopForceCharge).toHaveBeenCalledWith('car')
    unmount()
  })
})

describe('the guest row', () => {
  it('is not a link, has its charger and the mode switch; the mode needs a charger', async () => {
    const { el, unmount } = await mount(GuestCard, { chargers: CHARGERS, row: guestNow(CHARGERS) })
    const row = q(el, 'device-now-guest')!
    expect(row.tagName).toBe('DIV')
    expect(row.textContent).toContain('Not here')
    expect((el.querySelector('select') as HTMLSelectElement).value).toBe('none')
    const modes = [...el.querySelectorAll('.guest-mode')] as HTMLButtonElement[]
    expect(modes.map(b => b.textContent)).toEqual(['☀ PV', '⚡ Charge now'])
    expect(modes.every(b => b.disabled)).toBe(true)
    unmount()
  })

  it('plugged in shows its power and switches the mode', async () => {
    const chargers = [{ ...CHARGERS[0], session: { guest: true }, power_w: 3700 }]
    const { el, refresh, unmount } = await mount(GuestCard, { chargers, row: guestNow(chargers) })
    expect(q(el, 'device-now-power-guest')!.textContent).toContain('3.7')
    const modes = [...el.querySelectorAll('.guest-mode')] as HTMLButtonElement[]
    expect(modes[0].getAttribute('aria-pressed')).toBe('true')
    modes[1].click()
    await flush()
    expect(setGuestMode).toHaveBeenCalledWith('instant')
    expect(refresh).toHaveBeenCalled()
    unmount()
  })
})
