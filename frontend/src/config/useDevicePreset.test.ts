import { describe, expect, it } from 'vitest'
import { fillVariables } from './useDevicePreset'

describe('fillVariables', () => {
  it('fills the variables in texts, lists, keys and nested values', () => {
    const device = {
      type: 'homeassistant',
      capabilities: { power_w: { entity: 'sensor.{prefix}_power' }, '{prefix}_extra': ['{prefix}', 3] },
    }
    expect(fillVariables(device, { prefix: 'sn_123' })).toEqual({
      type: 'homeassistant',
      capabilities: { power_w: { entity: 'sensor.sn_123_power' }, sn_123_extra: ['sn_123', 3] },
    })
  })

  it('leaves a variable nobody filled in, and what is no variable', () => {
    expect(fillVariables('sensor.{other}_x {Not} {}', { prefix: 'a' })).toBe('sensor.{other}_x {Not} {}')
    expect(fillVariables(null, {})).toBeNull()
  })
})
