import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import LearningView from './LearningView.vue'

// Plotly needs a real browser: the chart is a stand-in that shows its traces.
vi.mock('../components/PlotlyChart.js', () => ({
  default: defineComponent({
    props: { traces: Array, layout: Object, height: String },
    setup: props => () => h('div', {
      class: 'chart-stub', 'data-types': (props.traces as any[]).map(t => t.type ?? 'line').join('|'),
    }, (props.traces as any[]).map(t => t.name).join('|')),
  }),
}))

const metric = (dev: Record<string, number | null>) => ({
  actual: [1, 2],
  forecast: Object.fromEntries(Object.keys(dev).map(l => [l, [1, 2.5]])),
  deviation: Object.fromEntries(Object.entries(dev).map(([l, v]) => [l, { value: v, days: v == null ? 0 : 3 }])),
})
const accuracy = {
  start: '2026-12-01T23:00:00+00:00', end: '2026-12-02T01:00:00+00:00', days: 7,
  t: ['2026-12-01T23:00:00+00:00', '2026-12-02T00:00:00+00:00'],
  leads: [0, 1, 2],
  price: metric({ 0: 0.004, 1: 0.021, 2: 0.03 }),
  solar: metric({ 0: 1.5, 1: 2.5, 2: 3.5 }),
  load: metric({ 0: 0.5, 1: 1.5, 2: null }),
}
let learned: unknown[] = []
const fetchForecastAccuracy = vi.fn(async (_days: number) => accuracy)
vi.mock('../api.js', () => ({
  fetchLearned: async () => learned,
  fetchForecastAccuracy: (days: number) => fetchForecastAccuracy(days),
  fetchChargers: async () => [],
  fetchVehicles: async () => [],
}))

async function mounted(query = '') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/learning', component: LearningView },
      { path: '/:any(.*)*', component: { render: () => null } },
    ],
  })
  router.push('/learning' + query)
  await router.isReady()
  const el = document.createElement('div')
  document.body.appendChild(el)
  const app = createApp({ render: () => h(LearningView) })
  app.use(router)
  app.provide('status', ref(null))
  app.mount(el)
  await settle()
  return { el, unmount: () => { app.unmount(); el.remove() } }
}
async function settle() {
  for (let i = 0; i < 4; i++) await nextTick()
  await new Promise(r => setTimeout(r, 0))
  await nextTick()
}
const q = (el: ParentNode, id: string) => el.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
const qa = (el: ParentNode, id: string) => [...el.querySelectorAll(`[data-testid="${id}"]`)] as HTMLElement[]
const buttons = (el: HTMLElement | null) => [...(el?.querySelectorAll('button') ?? [])] as HTMLButtonElement[]
const figures = (el: HTMLElement) => ['price', 'solar', 'load'].map(m => q(q(el, 'accuracy-' + m)!, 'accuracy-figure')!.textContent)

afterEach(() => { learned = []; fetchForecastAccuracy.mockClear() })

describe('LearningView', () => {
  it('shows prices, solar and consumption in this order, 1 day ahead and the last 7 days', async () => {
    const { el, unmount } = await mounted()
    expect(fetchForecastAccuracy).toHaveBeenCalledWith(7)
    const sections = [...el.querySelectorAll('[data-testid^="accuracy-"][class*="panel"]')].map(s => s.getAttribute('data-testid'))
    expect(sections).toEqual(['accuracy-price', 'accuracy-solar', 'accuracy-load'])
    expect(buttons(q(el, 'lead-switch')).map(b => b.textContent?.trim())).toEqual(['Same day', '1 day ahead', '2 days ahead'])
    expect(q(el, 'lead-switch')!.querySelector('.active')?.textContent?.trim()).toBe('1 day ahead')
    expect(figures(el)[0]).toMatch(/^Off by 2[.,]1 ct\/kWh/)
    expect(figures(el)[1]).toMatch(/^Off by 2[.,]5 kWh per day/)
    expect(el.querySelector('.chart-stub')?.textContent).toBe('Forecast made 1 day ahead|Price applied')
    unmount()
  })

  it('one lead switch drives all three charts', async () => {
    const { el, unmount } = await mounted()
    buttons(q(el, 'lead-switch'))[2].click()
    await settle()
    expect(figures(el)[0]).toMatch(/^Off by 3[.,]0 ct\/kWh/)
    expect(figures(el)[1]).toMatch(/^Off by 3[.,]5 kWh/)
    expect(figures(el)[2]).toBe('Not enough recorded yet')
    unmount()
  })

  it('reloads for another range', async () => {
    const { el, unmount } = await mounted()
    buttons(q(el, 'accuracy-range')).find(b => b.textContent?.includes('30'))!.click()
    await settle()
    expect(fetchForecastAccuracy).toHaveBeenLastCalledWith(30)
    unmount()
  })

  it('says how often the price stayed in its expected range', async () => {
    const { el, unmount } = await mounted()
    expect(q(el, 'accuracy-in-range')).toBeNull()
    unmount()
    ;(accuracy.price as any).range = { 1: { low: [0.5, 1], high: [1.5, 2.2], inside: 2, hours: 2 } }
    const again = await mounted()
    expect(q(again.el, 'accuracy-in-range')?.textContent).toContain('100 % of the hours')
    expect(again.el.querySelector('.chart-stub')?.textContent).toContain('Where 8 of 10 prices were expected')
    again.unmount()
    delete (accuracy.price as any).range
  })

  it('shows solar and consumption per day', async () => {
    const { el, unmount } = await mounted()
    const charts = [...el.querySelectorAll('.chart-stub')].map(c => c.textContent)
    expect(charts[0]).toBe('Forecast made 1 day ahead|Price applied') // prices stay per hour
    expect(charts[1]).toBe('Forecast made 1 day ahead|Measured')
    const types = [...el.querySelectorAll('.chart-stub')].map(c => c.getAttribute('data-types'))
    expect(types).toEqual(['line|line', 'bar|bar', 'bar|bar'])
    unmount()
  })

  it('keeps the learned models in a collapsed section', async () => {
    learned = [{ id: 'price:DE-LU', kind: 'price', zone: 'DE-LU', status: 'ok' }]
    const { el, unmount } = await mounted()
    const details = q(el, 'learned-models') as HTMLDetailsElement
    expect(details.tagName).toBe('DETAILS')
    expect(details.open).toBe(false)
    expect(details.querySelector('summary')?.textContent).toContain('Learned models')
    expect(q(details, 'learned-price')?.querySelector('a')?.getAttribute('href')).toContain('/learning/prices/price%3ADE-LU')
    unmount()
  })

  it('without models it says nothing is learned yet, and still compares the forecasts', async () => {
    const { el, unmount } = await mounted()
    expect(el.textContent).toContain('Nothing is learned yet')
    expect(q(el, 'learned-models')).toBeNull()
    expect(el.querySelectorAll('.chart-stub')).toHaveLength(3)
    unmount()
  })
})
