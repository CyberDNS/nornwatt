import { beforeEach, describe, expect, it, vi } from 'vitest'
import { SAVINGS_RANGES } from '../lib/savingsRange'

async function fresh() {
  vi.resetModules()
  return await import('./savingsRange')
}

describe('the savings range shown', () => {
  beforeEach(() => localStorage.clear())

  it('is 7 d until one is chosen, and kept in the browser', async () => {
    const m = await fresh()
    expect(m.savingsRange.value.days).toBe(7)
    m.chooseRange(SAVINGS_RANGES[3])
    expect(m.savingsRange.value.label).toBe('30 d')
    const again = await fresh()
    expect(again.savingsRange.value.days).toBe(30)
  })

  it('ignores a stored value that is not in the list', async () => {
    localStorage.setItem('nornwatt.savingsRange', '12')
    expect((await fresh()).savingsRange.value.days).toBe(7)
  })

  it('still works when the storage is unavailable', async () => {
    const m = await fresh()
    const get = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('denied') })
    expect(() => m.chooseRange(SAVINGS_RANGES[1])).not.toThrow()
    expect(m.savingsRange.value.days).toBe(3)
    get.mockRestore()
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('denied') })
    expect((await fresh()).savingsRange.value.days).toBe(7)
    vi.restoreAllMocks()
  })
})
