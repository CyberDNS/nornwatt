import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

const newPlot = vi.fn()
vi.mock('plotly.js-basic-dist-min', () => ({
  default: { newPlot: (...a: unknown[]) => newPlot(...a), react: vi.fn(), relayout: vi.fn(), purge: vi.fn() },
}))
globalThis.ResizeObserver ??= class { observe() {} disconnect() {} } as any

import ControllableDeviceCard from './ControllableDeviceCard.vue'

/* eslint-disable @typescript-eslint/no-explicit-any */
const step = (h: number, kw: number) => ({
  ts: new Date(Date.UTC(2026, 11, 17, h)).toISOString(), mode: kw ? 'charge_from_grid' : 'idle',
  planned_kw: kw, soc_pct: 50, reason: null, price: 0.25,
})
const CAR = {
  device_id: 'car', vehicle_id: 'car', category: 'vehicle', label: 'Car', capacity_kwh: 80, soc_pct: 66,
  connected: false, power_w: null,
  plan: { current_mode: 'idle', current_reason: null, next_change: null, steps: [step(17, 0), step(18, 11), step(19, 0)] },
  expected: { charger_id: 'cp', from: new Date(Date.UTC(2026, 11, 17, 18)).toISOString(), soc_pct: 55,
    probability: 0.8, target_soc_pct: 100, target_by: new Date(Date.UTC(2026, 11, 18, 5)).toISOString(),
    basis: 'habits', skipped: [] },
  not_expected: null,
}

async function mount(device: any) {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:p(.*)*', component: { render: () => null } }] })
  const app = createApp({ render: () => h(ControllableDeviceCard, { device }) })
  app.use(router)
  app.mount(el)
  await router.isReady()
  await nextTick()
  return el
}
const q = (el: Element, id: string) => el.querySelector(`[data-testid="${id}"]`) as HTMLElement | null

afterEach(() => { vi.clearAllMocks(); document.body.innerHTML = '' })

describe('ControllableDeviceCard, a car that is not plugged in', () => {
  it('draws the expected plan with the note next to it and the arrival in the chart', async () => {
    const el = await mount(CAR)
    expect(q(el, 'expected-session')!.textContent).toMatch(/^Not plugged in, expected .* \(80 % likely\), with about 55 %/)
    expect(q(el, 'plan-chart')).not.toBeNull()
    expect(q(el, 'nothing-planned')).toBeNull()
    const [, traces, layout] = newPlot.mock.calls[0] as [unknown, any[], any]
    expect(traces.some(t => t.yaxis === 'y3')).toBe(true)          // the prices
    expect(layout.shapes.some((s: any) => s.line?.dash === 'dash')).toBe(true)  // the expected arrival
  })

  it('still draws the chart (prices, horizon) when nothing is planned, with the note why', async () => {
    const el = await mount({ ...CAR, expected: null, not_expected: { reason: 'no_target' },
      plan: { ...CAR.plan, steps: [step(17, 0), step(18, 0)] } })
    expect(q(el, 'expected-session')!.textContent).toContain('no target, day override or learned need')
    expect(q(el, 'plan-chart')).not.toBeNull()
    expect(q(el, 'nothing-planned')).toBeNull()
    const [, traces] = newPlot.mock.calls[0] as [unknown, any[]]
    expect(traces.some(t => t.yaxis === 'y3')).toBe(true)
  })
})
