import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { i18n } from '@/i18n'
import DetailsFold from './DetailsFold.vue'

function mount(id = 'test.fold') {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const app = createApp({ render: () => h(DetailsFold, { id }, () => h('span', { 'data-testid': 'expert' }, 'paid 0.21')) })
  app.use(i18n)
  app.mount(el)
  return { el, app }
}
const q = (el: Element, id: string) => el.querySelector(`[data-testid="${id}"]`) as HTMLElement | null

beforeEach(() => localStorage.clear())
afterEach(() => { document.body.innerHTML = '' })

describe('DetailsFold', () => {
  it('is closed by default, with its contents not there yet', () => {
    const { el } = mount()
    const toggle = q(el, 'details-toggle')!
    expect(toggle.textContent).toContain('Details')
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(q(el, 'expert')).toBeNull()
  })

  it('shows its contents once opened, and closes again', async () => {
    const { el } = mount()
    q(el, 'details-toggle')!.click()
    await nextTick()
    expect(q(el, 'details-toggle')!.getAttribute('aria-expanded')).toBe('true')
    expect(q(el, 'expert')!.textContent).toBe('paid 0.21')
    q(el, 'details-toggle')!.click()
    await nextTick()
    expect(q(el, 'expert')).toBeNull()
  })

  it('this browser remembers an open fold, each fold by itself', async () => {
    const first = mount('a')
    q(first.el, 'details-toggle')!.click()
    await nextTick()
    first.app.unmount()
    expect(q(mount('a').el, 'expert')).not.toBeNull()
    expect(q(mount('b').el, 'expert')).toBeNull()
  })

  it('stays usable when the storage holds something else', () => {
    localStorage.setItem('nornwatt.details', 'not json')
    const { el } = mount()
    expect(q(el, 'details-toggle')!.getAttribute('aria-expanded')).toBe('false')
  })
})
