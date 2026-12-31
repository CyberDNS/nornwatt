import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { i18n } from '@/i18n'
import ReasonFold from './ReasonFold.vue'

function mount(n: number) {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const items = Array.from({ length: n }, (_, i) => `reason ${i + 1}`)
  const app = createApp({
    render: () => h(ReasonFold, { items }, {
      default: ({ items: shown }: { items: string[] }) => shown.map(r => h('p', { 'data-testid': 'row' }, r)),
    }),
  })
  app.use(i18n)
  app.mount(el)
  return el
}
const rows = (el: Element) => el.querySelectorAll('[data-testid="row"]').length
const more = (el: Element) => el.querySelector('[data-testid="reasons-more"]') as HTMLButtonElement | null

afterEach(() => { document.body.innerHTML = '' })

describe('ReasonFold', () => {
  it('shows two rows without a fold', () => {
    const el = mount(2)
    expect(rows(el)).toBe(2)
    expect(more(el)).toBeNull()
  })

  it('shows three rows without a fold', () => {
    const el = mount(3)
    expect(rows(el)).toBe(3)
    expect(more(el)).toBeNull()
  })

  it('folds the fourth row behind "more", opens it in place and folds it again', async () => {
    const el = mount(4)
    expect(rows(el)).toBe(3)
    expect(more(el)!.textContent).toContain('1 more')
    expect(more(el)!.getAttribute('aria-expanded')).toBe('false')
    more(el)!.click()
    await nextTick()
    expect(rows(el)).toBe(4)
    expect(more(el)!.textContent).toContain('less')
    more(el)!.click()
    await nextTick()
    expect(rows(el)).toBe(3)
  })
})
