import type { ProfilesResponse } from '../../lib/savingsProfile'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { registerFieldComponents } from '../../config/fields/index'
import { i18n } from '../../i18n'

// The options as the server sends them (core/savings_profiles.options_json),
// cut down to what the editor reads.
const choice = (label: string, choices: Record<string, string>, def: string) => ({
  kind: 'str', label, choices: Object.keys(choices), choice_labels: choices, default: def,
  choice_help: Object.fromEntries(Object.keys(choices).map(c => [c, `Help of ${c}.`])),
})
const time = (label: string, def: string, when: Record<string, unknown>) => ({ kind: 'str', label, default: def, widget: 'time', when })
const LIST: ProfilesResponse = {
  default: 1,
  max_user_profiles: 5,
  profiles: [{
    id: 1, name: 'Night house', kind: 'user', key: null, entity_id: 'savings', entities: [],
    created_at: '2026-12-01T00:00:00Z', since: '2026-12-01T00:00:00Z', pending: false, settings: {},
    devices: [
      { device_id: 'pv', kind: 'pv', label: 'Roof', setting: 'present', options: { mode: 'present' } },
      { device_id: 'bat', kind: 'battery', label: 'Battery', setting: 'night_charge',
        options: { mode: 'night_charge', charge_start: '01:00', charge_end: '05:00', level: 80 } },
      { device_id: 'wb', kind: 'charger', label: 'Wallbox', setting: 'window',
        options: { baseline: 'window', start: '23:00', end: '05:30' } },
      { device_id: 'boiler', kind: 'device', label: 'Water heater', setting: 'allowed_hours',
        options: { mode: 'allowed_hours', start: '22:00', end: '06:00' } },
    ],
  }],
  devices: [
    { device_id: 'pv', kind: 'pv', label: 'Roof', default: { mode: 'present' },
      fields: { mode: choice('PV', { present: 'There', absent: 'Not there' }, 'present') } },
    { device_id: 'bat', kind: 'battery', label: 'Battery', default: { mode: 'present' },
      fields: {
        mode: choice('Without Nornwatt the battery', { absent: 'Is not there', present: 'Self-consumption',
          night_charge: 'Night charge', peak_discharge: 'Peak hours' }, 'present'),
        charge_start: time('Charges from the grid from', '00:00', { mode: 'night_charge' }),
        charge_end: time('Charges until', '06:00', { mode: 'night_charge' }),
        level: { kind: 'float', label: 'Charge level (%)', default: 100, when: { mode: 'night_charge' } },
        peak_start: time('Covers the load from', '17:00', { mode: 'peak_discharge' }),
        peak_end: time('Covers the load until', '21:00', { mode: 'peak_discharge' }),
      } },
    { device_id: 'wb', kind: 'charger', label: 'Wallbox', default: { baseline: 'plug_in' },
      needs_pv: { choices: ['pv_surplus'], reason: 'needs PV, which this profile leaves out' },
      fields: {
        baseline: choice('Without Nornwatt it charges', { plug_in: 'At once', pv_surplus: 'From PV surplus',
          start_at: 'From a set time', window: 'In a time window' }, 'plug_in'),
        start: time('Starts at', '22:00', { baseline: ['start_at', 'window'] }),
        end: time('Stops at', '06:00', { baseline: 'window' }),
      } },
    { device_id: 'boiler', kind: 'device', label: 'Water heater', default: { mode: 'thermostat' },
      fields: {
        mode: choice('Without Nornwatt it runs', { thermostat: 'Plain thermostat', allowed_hours: 'Allowed hours' }, 'thermostat'),
        start: time('Allowed from', '22:00', { mode: 'allowed_hours' }),
        end: time('Allowed until', '06:00', { mode: 'allowed_hours' }),
      } },
  ],
}

const createSavingsProfile = vi.fn(async (_body: unknown) => ({ id: 7 }))
vi.mock('../../api', () => ({
  fetchSavingsProfiles: async () => LIST,
  createSavingsProfile: (body: unknown) => createSavingsProfile(body),
  deleteSavingsProfile: async () => ({}),
}))

const flush = async () => { for (let i = 0; i < 4; i++) await nextTick(); await new Promise(r => setTimeout(r, 0)) }

async function mount() {
  const { default: ProfileEditor } = await import('./ProfileEditor.vue')
  const el = document.createElement('div')
  document.body.appendChild(el)
  const app = createApp(ProfileEditor)
  app.use(i18n)
  registerFieldComponents(app)
  app.mount(el)
  await flush()
  return { el, unmount: () => { app.unmount(); el.remove() } }
}

const q = (el: Element, id: string) => el.querySelector(`[data-testid="${id}"]`) as HTMLElement
const device = (el: Element, id: string) => q(el, `profile-form-${id}`)
/** The choice of a device: the first dropdown of its form. */
const choiceOf = (el: Element, id: string) => device(el, id).querySelector('select') as HTMLSelectElement
const labels = (el: Element, id: string) => [...device(el, id).querySelectorAll('.cfg-name')].map(n => n.textContent?.trim())
async function pick(select: HTMLSelectElement, value: string) {
  select.value = value
  select.dispatchEvent(new Event('change'))
  await flush()
}
const optionTexts = (select: HTMLSelectElement) => [...select.options].map(o => o.textContent?.trim())

afterEach(() => { vi.clearAllMocks(); document.body.innerHTML = '' })

describe('the profile editor', () => {
  it('lists every option of each device type, the default marked, with the help of the option chosen', async () => {
    const { el, unmount } = await mount()
    q(el, 'profile-new').click()
    await flush()
    expect(optionTexts(choiceOf(el, 'bat'))).toEqual(
      ['Is not there', 'Self-consumption (default)', 'Night charge', 'Peak hours'])
    expect(optionTexts(choiceOf(el, 'boiler'))).toEqual(['Plain thermostat (default)', 'Allowed hours'])
    expect(choiceOf(el, 'wb').value).toBe('plug_in')
    expect(device(el, 'bat').textContent).toContain('Help of present.')
    unmount()
  })

  it('shows the fields of an option only while it is chosen, with their defaults', async () => {
    const { el, unmount } = await mount()
    q(el, 'profile-new').click()
    await flush()
    expect(labels(el, 'bat')).not.toContain('Charges until')
    await pick(choiceOf(el, 'bat'), 'night_charge')
    expect(labels(el, 'bat')).toEqual(expect.arrayContaining(
      ['Charges from the grid from', 'Charges until', 'Charge level (%)']))
    expect(labels(el, 'bat')).not.toContain('Covers the load from')
    expect(device(el, 'bat').textContent).toContain('Help of night_charge.')
    await pick(choiceOf(el, 'wb'), 'start_at')
    expect(labels(el, 'wb')).toContain('Starts at')
    expect(labels(el, 'wb')).not.toContain('Stops at')
    await pick(choiceOf(el, 'wb'), 'window')
    expect(labels(el, 'wb')).toEqual(expect.arrayContaining(['Starts at', 'Stops at']))
    await pick(choiceOf(el, 'bat'), 'present')
    expect(labels(el, 'bat')).not.toContain('Charges until')
    unmount()
  })

  it('shows a choice the device cannot take disabled, with the reason', async () => {
    const { el, unmount } = await mount()
    q(el, 'profile-new').click()
    await flush()
    const surplus = () => [...choiceOf(el, 'wb').options].find(o => o.value === 'pv_surplus')!
    expect(surplus().disabled).toBe(false)
    await pick(choiceOf(el, 'pv'), 'absent')
    expect(surplus().disabled).toBe(true)
    expect(surplus().textContent).toContain('needs PV, which this profile leaves out')
    unmount()
  })

  it('copies every option with its fields, and saving creates a new profile', async () => {
    const { el, unmount } = await mount()
    const copy = [...q(el, 'profile-row-1').querySelectorAll('button')].find(b => b.textContent?.includes('Copy as new'))!
    copy.click()
    await flush()
    expect(choiceOf(el, 'bat').value).toBe('night_charge')
    expect(choiceOf(el, 'wb').value).toBe('window')
    expect(choiceOf(el, 'boiler').value).toBe('allowed_hours')
    q(el, 'profile-form').dispatchEvent(new Event('submit'))
    await flush()
    expect(createSavingsProfile).toHaveBeenCalledTimes(1)
    expect(createSavingsProfile.mock.calls[0][0]).toEqual({
      name: 'Night house (copy)', entity_id: 'night_house_copy',
      settings: {
        pv: true,
        batteries: { bat: { mode: 'night_charge', charge_start: '01:00', charge_end: '05:00', level: 80 } },
        chargers: { wb: { baseline: 'window', start: '23:00', end: '05:30' } },
        devices: { boiler: { mode: 'allowed_hours', start: '22:00', end: '06:00' } },
      },
    })
    unmount()
  })
})
