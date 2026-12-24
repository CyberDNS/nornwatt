import type { Specs } from '../api'
import { describe, expect, it } from 'vitest'
import { setUse, useOf } from './dashboardUse'
import { inPart } from './fields/part'
import { maxCurrent } from './chargerCurrent'
import { connectionOf } from './connectionNeeds'
import { suggestId } from './deviceId'
import { bindingForm, directionText, invertFor } from './powerBinding'
import { levelOf, levelValue } from './tradeLevels'

describe('suggestId', () => {
  it('makes a valid id from a name', () => {
    expect(suggestId('SMA Battery', [])).toBe('sma_battery')
    expect(suggestId(' Kühltruhe (Café) ', [])).toBe('kuehltruhe_cafe')
    expect(suggestId('2. Auto', [])).toBe('device_2_auto')
    expect(suggestId('日本', [])).toBe('')
  })
  it('never repeats one that is used', () => {
    expect(suggestId('Car', ['car', 'car_2'])).toBe('car_3')
  })
})

describe('power bindings', () => {
  const specs: Specs = {
    source: { selector: true }, entity: { when: { source: 'single' } }, invert_sign: { when: { source: 'single' } },
    import_entity: { when: { source: 'split' } }, export_entity: { when: { source: 'split' } }, scale: {},
  }
  it('asks for one entity where power has one direction', () => {
    const form = bindingForm(specs, false, undefined)
    expect(Object.keys(form)).toEqual(['entity', 'invert_sign', 'scale'])
    expect(form.entity.when).toBeUndefined()
  })
  it('keeps the choice for two directions, and for a pair the file already has', () => {
    expect(bindingForm(specs, true, undefined).source).toBeDefined()
    expect(bindingForm(specs, false, { import_entity: 'sensor.a', export_entity: 'sensor.b' }).source).toBeDefined()
  })
  it('sets the sign of a one-way sensor from its past', () => {
    expect(invertFor('pv', false, 400)).toBe(true)
    expect(invertFor('pv', false, -400)).toBe(false)
    expect(invertFor('consumer', false, -80)).toBe(true)
    expect(invertFor('pv', false, 0.5)).toBe(true)
    expect(invertFor('pv', false, null)).toBe(true)
    expect(invertFor('consumer', false, null)).toBeNull()
    expect(invertFor('battery', true, 400)).toBeNull()
  })
  it('names the direction from 10 W on', () => {
    expect(directionText('pv', -10)).toBe('producing')
    expect(directionText('pv', 10)).toBe('producing')
    expect(directionText('pv', -9.9)).toBeNull()
    expect(directionText('meter', 500)).toBe('drawing from the grid')
  })
})

describe('charger current', () => {
  it('follows the power, and is left out where the default fits', () => {
    expect(maxCurrent({}, {})).toBeUndefined()
    expect(maxCurrent({ max_power_kw: 11 }, {})).toBeUndefined()
    expect(maxCurrent({ max_power_kw: 22 }, {})).toBe(32)
    expect(maxCurrent({ max_power_kw: 3.7 }, { phases: 1 })).toBeUndefined()
  })
})

describe('trade levels', () => {
  it('reads unset as what the server takes', () => {
    expect(levelOf(undefined, true, 1)).toBe('balanced')
    expect(levelOf(undefined, false, 1)).toBe('maximum')
    expect(levelOf(0, true, 1)).toBe('maximum')
    expect(levelOf(0.07, true, 1)).toBe('own')
  })
  it('scales with the currency', () => {
    expect(levelValue('careful', 10)).toBe(1)
    expect(levelOf(1, true, 10)).toBe('careful')
  })
})

it('names the connection a device needs', () => {
  expect(connectionOf('zendure', { connection: 'local' })).toBe('mqtt')
  expect(connectionOf('zendure', {})).toBeNull()
  expect(connectionOf('ocpp', {})).toBe('ocpp')
  expect(connectionOf('homeassistant_sensor', {})).toBe('homeassistant')
})

describe('the use of an Energy dashboard device', () => {
  const e = { stat: 'sensor.wash_kwh', keys: ['sensor.wash_kwh', 'sensor.wash_w', 'washer'] }
  it('finds the device under any of its names', () => {
    expect(useOf(e, { exclude: ['Washer'] })).toBe('left_out')
    expect(useOf(e, { heating_cooling: ['sensor.wash_w'] })).toBe('heating_cooling')
    expect(useOf(e, {})).toBe('appliance')
  })
  it('replaces every name it had, and keeps the other entries', () => {
    const v = setUse(e, 'heating_cooling', { import_consumers: true, exclude: ['Washer', 'Car'] })
    expect(v).toEqual({ import_consumers: true, exclude: ['Car'], heating_cooling: ['sensor.wash_kwh'] })
    expect(setUse(e, 'appliance', v)).toEqual({ import_consumers: true, exclude: ['Car'] })
  })
})

it('puts an object with fields of both kinds into both parts', () => {
  const mixed = { kind: 'dict', fields: { a: {}, b: { advanced: true } } }
  expect([inPart(mixed, 'main'), inPart(mixed, 'expert')]).toEqual([true, true])
  expect([inPart({ kind: 'dict', fields: { a: {} } }, 'main'), inPart({ kind: 'dict', fields: { a: {} } }, 'expert')]).toEqual([true, false])
  expect(inPart({ ...mixed, advanced: true }, 'main')).toBe(false)
})
