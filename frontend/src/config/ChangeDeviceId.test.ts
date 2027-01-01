import { afterEach, describe, expect, it, vi } from 'vitest'
import { computed, createApp, h, nextTick, ref } from 'vue'
import { i18n } from '@/i18n'
import ChangeDeviceId from './ChangeDeviceId.vue'

// The devices the server runs: what cfg.load() finds.
let onServer = ['heater']
const ids = ref<string[]>(['heater'])
const load = vi.fn(async () => { ids.value = [...onServer] })
vi.mock('./useConfig', () => ({
  useConfig: () => ({
    devices: computed(() => ids.value.map(id => ({ id, label: id, category: 'consumer' }))),
    file: ref({ revision: 'r1' }), load,
  }),
}))
let answer: Record<string, unknown> = {}
const renameDevice = vi.fn(async () => answer)
vi.mock('../api', () => ({
  fetchDeviceData: async () => ({ device_id: 'heater', kinds: ['history'], home_assistant: 'heater' }),
  renameDevice: (...args: unknown[]) => renameDevice(...(args as [])),
}))

async function changedTo(newId: string) {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const done = vi.fn()
  const app = createApp({ render: () => h(ChangeDeviceId, { deviceId: 'heater', onDone: done }) })
  app.use(i18n)
  app.mount(el)
  await nextTick()
  ;(el.querySelector('button') as HTMLButtonElement).click()
  await new Promise(r => setTimeout(r, 0))
  const input = el.querySelector('input') as HTMLInputElement
  input.value = newId
  input.dispatchEvent(new Event('input'))
  await nextTick()
  ;([...el.querySelectorAll('button')].find(b => b.textContent?.includes('Change to')) as HTMLButtonElement).click()
  for (let i = 0; i < 4; i++) await new Promise(r => setTimeout(r, 0))
  return { el, done, unmount: () => { app.unmount(); el.remove() } }
}

afterEach(() => { onServer = ['heater']; ids.value = ['heater']; load.mockClear(); renameDevice.mockClear() })

describe('ChangeDeviceId', () => {
  it('closes and reports the new id on the answer', async () => {
    answer = { ok: true, errors: [], device_id: 'radiator' }
    onServer = ['radiator']
    const { el, done, unmount } = await changedTo('radiator')
    expect(renameDevice).toHaveBeenCalledWith('heater', 'radiator', 'r1')
    expect(done).toHaveBeenCalledWith('radiator')
    expect(el.querySelector('[role=alert]')).toBeNull()
    unmount()
  })

  it('takes a lost answer for done when the server runs the new id', async () => {
    answer = { ok: false, errors: ['Server not reachable: Failed to fetch'] }
    onServer = ['radiator']
    const { el, done, unmount } = await changedTo('radiator')
    expect(done).toHaveBeenCalledWith('radiator')
    expect(el.querySelector('[role=alert]')).toBeNull()
    unmount()
  })

  it('says a lost answer when the server still runs the old id', async () => {
    answer = { ok: false, errors: ['Server not reachable: Failed to fetch'] }
    const { el, done, unmount } = await changedTo('radiator')
    expect(done).not.toHaveBeenCalled()
    expect(el.querySelector('[role=alert]')?.textContent).toContain('Failed to fetch')
    unmount()
  })

  it('shows a refusal of the server without looking again', async () => {
    answer = { ok: false, status: 422, errors: ['data of another device is stored under radiator'] }
    const { el, done, unmount } = await changedTo('radiator')
    expect(done).not.toHaveBeenCalled()
    expect(load).not.toHaveBeenCalled()
    expect(el.querySelector('[role=alert]')?.textContent).toContain('another device')
    unmount()
  })
})
