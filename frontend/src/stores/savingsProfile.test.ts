import { beforeEach, describe, expect, it, vi } from 'vitest'

async function fresh() {
  vi.resetModules()
  return await import('./savingsProfile')
}

describe('the comparison profile chosen', () => {
  beforeEach(() => localStorage.clear())

  it('is none until one is chosen, and kept in the browser', async () => {
    const m = await fresh()
    expect(m.chosenProfile.value).toBeNull()
    m.chooseProfile(2)
    const again = await fresh()
    expect(again.chosenProfile.value).toBe(2)
    again.chooseProfile(null)
    expect(localStorage.getItem('nornwatt.savingsProfile')).toBeNull()
  })

  it('ignores a stored value that is no profile id', async () => {
    localStorage.setItem('nornwatt.savingsProfile', 'abc')
    expect((await fresh()).chosenProfile.value).toBeNull()
  })
})
