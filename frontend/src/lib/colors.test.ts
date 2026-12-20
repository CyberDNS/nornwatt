import type { Appearance, ColourDevice } from './colors'
import { describe, expect, it } from 'vitest'
import { resolve } from './colors'

// The palette and groups as the server sends them (core/appearance).
const PALETTE = [
  ['blue', '#2a78d6', '#3987e5'], ['orange', '#eb6834', '#d95926'], ['green', '#1baf7a', '#199e70'],
  ['violet', '#6250d6', '#9085e9'], ['amber', '#b86e00', '#c98500'], ['teal', '#0b97b0', '#1fb0c8'],
  ['red', '#e34948', '#e66767'], ['magenta', '#b23fc3', '#c560d6'], ['lime', '#6f9a00', '#6f9e10'],
  ['pink', '#e87ba4', '#d55181'], ['gold', '#eda100', '#c09200'],
].map(([name, light, dark]) => ({ name, label: name, light, dark }))
const GROUPS = ([
  ['solar', 'amber'], ['battery', 'blue'], ['car', 'green'], ['heating', 'orange'], ['appliance', 'violet'],
  ['home', 'violet'], ['grid_import', 'red'], ['grid_export', 'pink'],
] as const).map(([key, d]) => ({ key, label: key, default: d }))
const hex = (name: string, dark = false) => PALETTE.find(s => s.name === name)![dark ? 'dark' : 'light']

const bat = (id: string, color: string | null = null): ColourDevice => ({ id, group: 'battery', category: 'battery', color })
const car = (id: string, color: string | null = null): ColourDevice => ({ id, group: 'car', category: 'vehicle', color })
const app = (devices: ColourDevice[], groups: Appearance['configured']['groups'] = {}): Appearance =>
  ({ palette: PALETTE, groups: GROUPS, configured: { groups, devices } })

describe('group colours', () => {
  it('are the defaults without a setting, in the light and the dark theme', () => {
    const light = resolve(app([]), false)
    const dark = resolve(app([]), true)
    expect(light.group('solar')).toBe('#b86e00')
    expect(dark.group('solar')).toBe('#c98500')
    expect(light.group('appliance')).toBe(light.group('home'))
    expect(light.group('grid_import')).toBe('#e34948')
  })

  it('follow the configuration; an unknown name keeps the default', () => {
    const r = resolve(app([], { solar: 'gold', battery: 'nope' }), true)
    expect(r.group('solar')).toBe(hex('gold', true))
    expect(r.groupSwatch('solar')).toBe('gold')
    expect(r.group('battery')).toBe(hex('blue', true))
  })

  it('fall back to the given colours before the palette is loaded', () => {
    const r = resolve(null, false, key => `token-${key}`)
    expect(r.group('car')).toBe('token-car')
    expect(r.device('anything', 'car')).toBe('token-car')
  })
})

describe('device colours', () => {
  it('the only device of its group has the group colour (also a changed one)', () => {
    expect(resolve(app([bat('b1')]), false).device('b1')).toBe(hex('blue'))
    expect(resolve(app([bat('b1')], { battery: 'teal' }), true).device('b1')).toBe(hex('teal', true))
    // A car and a charger do not share it.
    const r = resolve(app([car('c1'), { id: 'wb', group: 'car', category: 'charger' }]), false)
    expect(r.device('c1')).toBe(hex('green'))
    expect(r.device('wb')).toBe(hex('green'))
  })

  it('a configured colour wins, in either theme', () => {
    const devices = [bat('b1', 'magenta'), bat('b2')]
    expect(resolve(app(devices), false).device('b1')).toBe(hex('magenta'))
    expect(resolve(app(devices), true).device('b1')).toBe(hex('magenta', true))
    // An unknown name is automatic.
    expect(resolve(app([bat('b1', 'beige')]), false).device('b1')).toBe(hex('blue'))
  })

  it('several devices get distinct automatic colours outside the other groups', () => {
    const r = resolve(app([bat('b1'), bat('b2'), bat('b3')]), false)
    const names = ['b1', 'b2', 'b3'].map(id => r.deviceSwatch(id))
    expect(new Set(names).size).toBe(3)
    for (const n of names) expect(['amber', 'green', 'orange', 'violet', 'red', 'pink']).not.toContain(n)
    // Not a configured colour of another device of the group either.
    const mixed = resolve(app([bat('b1', 'teal'), bat('b2'), bat('b3')]), false)
    expect(['b2', 'b3'].map(id => mixed.deviceSwatch(id))).not.toContain('teal')
  })

  it('an automatic colour stays when another device is added or removed', () => {
    const three = resolve(app([bat('b1'), bat('b2'), bat('b3')]), false)
    const four = resolve(app([bat('b1'), bat('b2'), bat('b3'), bat('house_battery_4')]), false)
    const two = resolve(app([bat('b1'), bat('b3')]), false)
    for (const id of ['b1', 'b2', 'b3']) expect(four.device(id)).toBe(three.device(id))
    for (const id of ['b1', 'b3']) expect(two.device(id)).toBe(three.device(id))
  })

  it('is the same whichever page asks: by id, with or without the group', () => {
    const r = resolve(app([bat('b1'), bat('b2'), car('c1'), car('c2')]), false)
    expect(r.device('c2', 'car')).toBe(r.device('c2'))
    expect(r.device('c1')).not.toBe(r.device('c2'))
    // An id that is not a device (the batteries together, the guest car): the group's.
    expect(r.device('batteries', 'battery')).toBe(r.group('battery'))
    expect(r.device('guest', 'car')).toBe(r.group('car'))
  })
})
