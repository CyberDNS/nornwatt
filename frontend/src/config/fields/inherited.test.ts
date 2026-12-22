import { describe, expect, it } from 'vitest'
import { defaultMark, inheritedNote, inheritedPlaceholder } from './inherited'

const zone = { kind: 'str', default: 'Europe/Zurich', default_source: 'homeassistant', default_note: 'Europe/Zurich, from Home Assistant' }
const currency = { kind: 'str', default: 'EUR', default_source: 'fallback', default_note: 'Euro (EUR) (default)' }
const plain = { kind: 'float', default: 5 }

describe('inherited values of empty settings', () => {
  it('names the value and where it comes from while the setting is empty', () => {
    expect(inheritedNote(zone, undefined)).toBe('Europe/Zurich, from Home Assistant')
    expect(inheritedNote(zone, '')).toBe('Europe/Zurich, from Home Assistant')
    expect(inheritedNote(currency, null)).toBe('Euro (EUR) (default)')
  })

  it('says nothing once a value is set', () => {
    expect(inheritedNote(zone, 'Europe/Oslo')).toBe('')
  })

  it('keeps the plain default of other settings', () => {
    expect(inheritedNote(plain, undefined)).toBe('default: 5')
    expect(inheritedNote({ kind: 'str' }, undefined)).toBe('')
    expect(inheritedPlaceholder(plain)).toBe('default: 5')
  })

  it('shows the inherited value in the empty field', () => {
    expect(inheritedPlaceholder(zone)).toBe('Europe/Zurich, from Home Assistant')
  })

  it('marks the default option of a dropdown by its source', () => {
    expect(defaultMark(zone)).toBe(' (from Home Assistant)')
    expect(defaultMark(currency)).toBe(' (default)')
    expect(defaultMark(plain)).toBe(' (default)')
  })
})
