import { beforeEach, describe, expect, it, vi } from 'vitest'

async function fresh() {
  vi.resetModules()
  return await import('./useTimelineView')
}

describe('useTimelineView', () => {
  beforeEach(() => localStorage.clear())

  it('starts with the short view and keeps the choice across reloads', async () => {
    const first = await fresh()
    expect(first.useTimelineView().view.value).toBe('short')
    first.setTimelineView('mid')
    expect(localStorage.getItem('nornwatt.timelineView')).toBe('mid')
    const reloaded = await fresh()
    expect(reloaded.useTimelineView().view.value).toBe('mid')
  })

  it('is one choice for every page', async () => {
    const m = await fresh()
    m.useTimelineView().setView('long')
    expect(m.useTimelineView().view.value).toBe('long')
  })

  it('falls back to short for a stored value it does not know', async () => {
    localStorage.setItem('nornwatt.timelineView', 'decade')
    expect((await fresh()).useTimelineView().view.value).toBe('short')
  })
})
