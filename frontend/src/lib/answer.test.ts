import { describe, expect, it } from 'vitest'
import { answerOf } from './answer'

const now = new Date(2026, 11, 17, 21, 0)
const next = {
  at: new Date(2026, 11, 18, 2, 0), deviceId: 'bat', label: 'Battery', to: '/devices/bat',
  text: 'starts charging', reason: null,
}

describe('answerOf', () => {
  it('all fine: says so, and what happens next', () => {
    const a = answerOf({ devices: 3, problems: 0, next, loaded: true, now })
    expect(a.tone).toBe('ok')
    expect(a.parts).toEqual(['All fine', 'Battery starts charging · tomorrow 02:00'])
  })

  it('a problem: the banner says it, the line only says what is next', () => {
    const a = answerOf({ devices: 3, problems: 1, next, loaded: true, now })
    expect(a.tone).toBe('neutral')
    expect(a.parts).toEqual(['Battery starts charging · tomorrow 02:00'])
  })

  it('nothing planned to change', () => {
    expect(answerOf({ devices: 3, problems: 0, next: null, loaded: true, now }).parts)
      .toEqual(['All fine', 'Nothing planned to change'])
  })

  it('the plan not loaded yet', () => {
    expect(answerOf({ devices: 3, problems: 0, next: null, loaded: false, now }).parts[1]).toBe('Waiting for the plan')
  })

  it('no devices yet', () => {
    const a = answerOf({ devices: 0, problems: 0, next: null, loaded: true, now })
    expect(a).toEqual({ tone: 'neutral', parts: ['No devices yet'] })
  })
})
