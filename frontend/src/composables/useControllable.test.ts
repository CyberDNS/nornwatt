import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick } from 'vue'

const fetchControllable = vi.fn()
vi.mock('../api', () => ({ fetchControllable: () => fetchControllable() }))

const device = (id: string) => ({ device_id: id, label: id, category: 'battery', plan: { current_mode: 'idle', steps: [] } })

async function fresh() {
  vi.resetModules()
  const { useControllable } = await import('./useControllable')
  const { planVersion } = await import('../stores/status')
  function mount() {
    let used!: ReturnType<typeof useControllable>
    const app = createApp(defineComponent({ setup() { used = useControllable(); return () => h('div') } }))
    app.mount(document.createElement('div'))
    return { used, unmount: () => app.unmount() }
  }
  return { mount, planVersion }
}
const settle = async () => { await vi.advanceTimersByTimeAsync(0); await nextTick() }

describe('useControllable', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    fetchControllable.mockReset()
    fetchControllable.mockResolvedValue({ devices: [device('bat')] })
  })
  afterEach(() => vi.useRealTimers())

  it('asks once for every component mounted together, and shares the answer', async () => {
    const { mount } = await fresh()
    const a = mount()
    const b = mount()
    expect(a.used.loaded.value).toBe(false)
    await settle()
    expect(fetchControllable).toHaveBeenCalledTimes(1)
    expect(a.used.devices.value.map(d => d.device_id)).toEqual(['bat'])
    expect(b.used.devices).toBe(a.used.devices)
    expect(a.used.loaded.value).toBe(true)
    expect(a.used.entryOf('bat')?.label).toBe('bat')
    expect(a.used.entryOf('other')).toBeUndefined()
    a.unmount(); b.unmount()
  })

  it('asks again every minute and on a new plan, while a component uses it', async () => {
    const { mount, planVersion } = await fresh()
    const a = mount()
    const b = mount()
    await settle()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(fetchControllable).toHaveBeenCalledTimes(2)
    // The component that was first leaves: the other one is still served.
    a.unmount()
    planVersion.value++
    await settle()
    expect(fetchControllable).toHaveBeenCalledTimes(3)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(fetchControllable).toHaveBeenCalledTimes(4)
    b.unmount()
    planVersion.value++
    await vi.advanceTimersByTimeAsync(180_000)
    expect(fetchControllable).toHaveBeenCalledTimes(4)
  })

  it('keeps the last plan when the server does not answer, and re-stamps now', async () => {
    const { mount } = await fresh()
    const a = mount()
    await settle()
    const before = a.used.now.value
    fetchControllable.mockRejectedValueOnce(new Error('down'))
    await vi.advanceTimersByTimeAsync(60_000)
    expect(a.used.devices.value).toHaveLength(1)
    expect(a.used.now.value.getTime()).toBeGreaterThan(before.getTime())
    a.unmount()
  })
})
