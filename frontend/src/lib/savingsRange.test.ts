import { describe, expect, it } from 'vitest'
import { rangeWords, savedHeader, SAVINGS_RANGES } from './savingsRange'

describe('the savings ranges', () => {
  it('names the window', () => {
    expect(rangeWords(SAVINGS_RANGES[0])).toBe('today')
    expect(rangeWords(SAVINGS_RANGES[4])).toBe('last 90 days')
  })

  it('words the Saved header without a comma for today', () => {
    expect(savedHeader(SAVINGS_RANGES[0])).toBe('Saved today')
    expect(savedHeader(SAVINGS_RANGES[3])).toBe('Saved, last 30 days')
  })
})
