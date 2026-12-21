import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h } from 'vue'
import { usePolling } from './usePolling'

function mount(setup: () => void) {
  const app = createApp(defineComponent({ setup() { setup(); return () => h('div') } }))
  app.mount(document.createElement('div'))
  return () => app.unmount()
}

describe('usePolling', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('runs at once, then every interval, until the component is unmounted', () => {
    const fn = vi.fn()
    const unmount = mount(() => usePolling(fn, 1000))
    expect(fn).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(999)
    expect(fn).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(1)
    expect(fn).toHaveBeenCalledTimes(2)
    unmount()
    vi.advanceTimersByTime(5000)
    expect(fn).toHaveBeenCalledTimes(2)
  })

  it('waits for the first interval without immediate', () => {
    const fn = vi.fn()
    const unmount = mount(() => usePolling(fn, 1000, { immediate: false }))
    expect(fn).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1000)
    expect(fn).toHaveBeenCalledTimes(1)
    unmount()
  })
})
