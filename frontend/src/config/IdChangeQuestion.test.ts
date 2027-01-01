import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import type { IdQuestion } from '../api'
import { i18n } from '@/i18n'
import IdChangeQuestion from './IdChangeQuestion.vue'

const answerIdChange = vi.fn(async () => ({ ok: true, errors: [] as string[], moved: true }))
vi.mock('../api', () => ({ answerIdChange: (...args: unknown[]) => answerIdChange(...(args as [])) }))

const candidate = (id: string, label: string, clear = true) => ({ id, label, type: 'modbus', clear })

async function mounted(question: IdQuestion) {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const answered = vi.fn()
  const app = createApp({ render: () => h(IdChangeQuestion, { question, onAnswered: answered }) })
  app.use(i18n)
  app.mount(el)
  await nextTick()
  return { el, answered, unmount: () => { app.unmount(); el.remove() } }
}
const button = (el: Element, text: string) =>
  [...el.querySelectorAll('button')].find(b => b.textContent?.includes(text)) as HTMLButtonElement

afterEach(() => answerIdChange.mockClear())

describe('IdChangeQuestion', () => {
  it('names the one clear match and moves its data on "Yes"', async () => {
    const { el, answered, unmount } = await mounted({
      device_id: 'radiator', label: 'Radiator', category: 'consumer', suggested: 'heater',
      candidates: [candidate('heater', 'Heater')] })
    expect(el.querySelector('h3')?.textContent).toContain('Is Radiator the same device as Heater?')
    expect(el.querySelector('input[type=radio]')).toBeNull()
    button(el, 'Yes, move the data').click()
    await new Promise(r => setTimeout(r, 0))
    expect(answerIdChange).toHaveBeenCalledWith('radiator', 'move', 'heater')
    expect(answered).toHaveBeenCalledWith(true, 'heater')
    unmount()
  })

  it('names the old id when only the id changed', async () => {
    const { el, unmount } = await mounted({
      device_id: 'garage', label: 'Battery', category: 'battery', suggested: 'battery',
      candidates: [candidate('battery', 'Battery')] })
    expect(el.querySelector('h3')?.textContent).toContain('same device as Battery with the ID battery?')
    unmount()
  })

  it('asks to pick without a clear match and keeps "Yes" off until one is picked', async () => {
    const { el, unmount } = await mounted({
      device_id: 'new_bat', label: 'New', category: 'battery', suggested: null,
      candidates: [candidate('a', 'A', false), candidate('b', 'B', false)] })
    expect(el.querySelectorAll('input[type=radio]').length).toBe(2)
    expect(button(el, 'Yes, move the data').disabled).toBe(true)
    button(el, 'No, it is a new device').click()
    await new Promise(r => setTimeout(r, 0))
    expect(answerIdChange).toHaveBeenCalledWith('new_bat', 'new', null)
    unmount()
  })
})
