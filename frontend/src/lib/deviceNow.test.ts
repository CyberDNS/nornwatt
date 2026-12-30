import { describe, expect, it } from 'vitest'
import {
  applianceNow, batteryNow, carNow, chargerNow, factBadges, guestNow, heatingNow, inText, meterNow, nextChange, nowRow,
  powerBar, solarNow, withFacts,
} from './deviceNow'

const NOW = new Date(2026, 11, 9, 12, 0)
const plan = (mode: string, minutes: number) => ({ plan: { current_mode: 'idle', next_change: { mode, in_minutes: minutes } } })
const badges = (r: { badges: { text: string }[] }) => r.badges.map(b => b.text)

describe('deviceNow', () => {
  it('says when the next change comes', () => {
    expect(inText(25)).toBe('in 25 min')
    expect(inText(120)).toBe('in 2 h')
    expect(inText(210)).toBe('in 3.5 h')
    expect(nextChange(plan('charge_from_grid', 120), NOW)).toBe('starts charging from the grid 14:00 · in 2 h')
    expect(nextChange(plan('idle', 30), NOW)).toBe('goes idle 12:30 · in 30 min')
    expect(nextChange(plan('run', 13 * 60), NOW)).toBe('starts running tomorrow 01:00 · in 13 h')
    expect(nextChange({ plan: { next_change: null } }, NOW)).toBeNull()
    expect(nextChange(undefined, NOW)).toBeNull()
  })

  it('shows a battery charging, discharging or idle with its power, both ways, and its charge level', () => {
    const entry = { ...plan('discharge', 60), max_charge_kw: 5, max_discharge_kw: 4 }
    const r = batteryNow({ device_id: 'b', label: 'Battery', power_w: 2500, soc_pct: 55 }, entry, NOW)
    expect(r).toMatchObject({ kind: 'battery', active: true, powerW: 2500, maxW: 5000, maxOutW: 4000, socPct: 55,
      next: 'starts discharging 13:00 · in 1 h' })
    expect(badges(r)).toEqual(['Charging'])
    expect(powerBar(r, 1000)).toEqual({ share: 0.5, out: false, twoWay: true })
    const out = batteryNow({ device_id: 'b', power_w: -1000, soc_pct: 40 }, entry)
    expect(badges(out)).toEqual(['Discharging'])
    expect(powerBar(out, 1000)).toEqual({ share: 0.25, out: true, twoWay: true })
    const idle = batteryNow({ device_id: 'b', power_w: 3, soc_pct: 40 })
    expect(idle).toMatchObject({ active: false, next: null, label: 'b' })
    expect(badges(idle)).toEqual(['Idle'])
    expect(powerBar(idle, 1000).share).toBe(0)
  })

  it('shows heating and cooling with its power and the temperature', () => {
    const cooler = heatingNow({ device_id: 'aq', label: 'Aquarium', power_w: 150 },
      { ...plan('idle', 45), direction: 'reduces', current_value: 19.07, unit: '°C', rated_power_kw: 0.15 }, NOW)
    expect(cooler).toMatchObject({ kind: 'heating', powerW: 150, maxW: 150, value: '19.1 °C', next: 'goes idle 12:45 · in 45 min' })
    expect(badges(cooler)).toEqual(['Cooling'])
    expect(powerBar(cooler, 1000).share).toBe(1)
    const pump = heatingNow({ device_id: 'hp', label: 'Heat pump', power_w: 2100 })
    expect(pump).toMatchObject({ value: null, next: null, maxW: null })
    expect(badges(pump)).toEqual(['Running'])
    // Without a maximum, scaled to the largest in its card.
    expect(powerBar(pump, 4200).share).toBe(0.5)
    expect(badges(heatingNow({ device_id: 'hp', power_w: 0 }))).toEqual(['Idle'])
  })

  it('shows an appliance running with its power, a consumer without a meter as expected', () => {
    expect(applianceNow({ device_id: 'tv', power_w: 201 })).toMatchObject({ powerW: 201, active: true, estimated: false })
    expect(applianceNow({ device_id: 'base', power_w: 300, is_virtual: true, forecast_power_w: 280 }))
      .toMatchObject({ powerW: 280, estimated: true })
    expect(badges(applianceNow({ device_id: 'tv', power_w: 2 }))).toEqual(['Idle'])
  })

  it('shows a device with only an energy meter as still learning, not as idle at 0 W', () => {
    const fridge = { device_id: 'fridge', power_w: 0, is_virtual: true, forecast_power_w: null, learning: true }
    expect(applianceNow(fridge)).toMatchObject({ learning: true, active: false })
    expect(badges(applianceNow(fridge))).toEqual(['Still learning'])
    expect(badges(heatingNow(fridge))).toEqual(['Still learning'])
  })

  it('shows a car with where it is plugged in, its goal and target, or the next change', () => {
    const car = { vehicle_id: 'c', label: 'Car', connected: true, charger_label: 'Garage', soc_pct: 29, power_w: 0, max_charge_kw: 11 }
    const target = new Date(2026, 11, 10, 7, 0).toISOString()
    const r = carNow({ ...car, goal: { target_soc_pct: 80, target_by: target } }, plan('charge_phase2', 120), NOW)
    expect(r).toMatchObject({ kind: 'car', socPct: 29, targetPct: 80, maxW: 11000, goal: '80 % by tomorrow 07:00',
      next: 'starts charging 14:00 · in 2 h' })
    expect(r.badges).toEqual([{ text: 'Garage', tone: 'info', icon: 'plug' }])
    const forced = carNow({ ...car, power_w: 7400, force_charge: { target_soc_pct: 90 } }, plan('idle', 60), NOW)
    expect(forced).toMatchObject({ active: true, goal: 'charging now to 90 %', targetPct: 90, next: null })
    expect(badges(forced)).toEqual(['Charging', 'Garage'])
    const away = carNow({ ...car, connected: false }, plan('charge_phase2', 60), NOW)
    expect(away).toMatchObject({ next: null })
    expect(away.badges).toEqual([{ text: 'Not plugged in', tone: 'muted', icon: 'unplug' }])
  })

  it('shows a car charging with its charger\'s power from /api/vehicles', () => {
    const r = carNow({ vehicle_id: 'c', label: 'Car', connected: true, charger_label: 'Garage', soc_pct: 64,
      power_w: 10300, max_charge_kw: 11, goal: { target_soc_pct: 100, target_by: new Date(2026, 11, 10, 8, 35).toISOString() } },
    plan('charge_phase2', 0), NOW)
    expect(r).toMatchObject({ active: true, powerW: 10300 })
    expect(badges(r)).toEqual(['Charging', 'Garage'])
    expect(carNow({ vehicle_id: 'c', connected: false, power_w: null })).toMatchObject({ active: false, powerW: 0 })
  })

  it('does not say a charging car "starts charging", it says when charging stops', () => {
    const charging = (mode: string, minutes: number) => ({ plan: { current_mode: 'charge_from_grid', next_change: { mode, in_minutes: minutes } } })
    const car = { vehicle_id: 'c', label: 'Car', connected: true, charger_label: 'Garage', soc_pct: 74, power_w: 10440, max_charge_kw: 11,
      goal: { target_soc_pct: 100, target_by: new Date(2026, 11, 10, 8, 35).toISOString() } }
    // charges straight through to the goal (ends 08:30, goal 08:35): the end of charging
    expect(carNow(car, charging('idle', 20.5 * 60), NOW).next).toBe('stops charging tomorrow 08:30 · in 21 h')
    // a pause hours before the deadline still shows
    expect(carNow(car, charging('idle', 3 * 60), NOW).next).toBe('stops charging 15:00 · in 3 h')
  })

  it('says a battery that charges then goes off stops charging or discharging', () => {
    const e = (cur: string) => ({ plan: { current_mode: cur, next_change: { mode: 'idle', in_minutes: 60 } } })
    expect(nextChange(e('charge_from_pv'), NOW)).toBe('stops charging 13:00 · in 1 h')
    expect(nextChange(e('grid_feed_in'), NOW)).toBe('stops discharging 13:00 · in 1 h')
  })

  it('warns when the plan cannot bring a car to its goal', () => {
    const by = new Date(2026, 11, 10, 8, 35).toISOString()
    const car = { vehicle_id: 'c', label: 'Car', connected: true, soc_pct: 40, power_w: 11000, max_charge_kw: 11 }
    const e = plan('idle', 60)
    const miss = carNow({ ...car, goal: { target_soc_pct: 100, target_by: by, expected_soc_pct: 91.6 } }, e, NOW)
    expect(miss.warning).toBe('will miss its goal: 92 % at tomorrow 08:35 (8 % short)')
    expect(carNow({ ...car, goal: { target_soc_pct: 100, target_by: by, expected_soc_pct: 100 } }, e, NOW).warning).toBeNull()
    expect(carNow({ ...car, goal: { target_soc_pct: 100, target_by: by, expected_soc_pct: null } }, e, NOW).warning).toBeNull()
    expect(carNow({ ...car, connected: false, goal: { target_soc_pct: 100, target_by: by, expected_soc_pct: 50 } }, e, NOW).warning).toBeNull()
  })

  it('the guest car is plugged in, expected at a charger or not here', () => {
    const cp = { charger_id: 'cp', label: 'Wallbox', session: null, next_vehicle: null, power_w: 0 }
    const away = guestNow([cp])
    expect(away).toMatchObject({ id: 'guest', label: 'Guest car', kind: 'car', active: false, powerW: 0 })
    expect(away.badges).toEqual([{ text: 'Not here', tone: 'muted', icon: 'unplug' }])
    expect(guestNow([{ ...cp, next_vehicle: 'guest' }]).badges).toEqual([{ text: 'Expected at Wallbox', tone: 'muted', icon: 'plug' }])
    // Plugged in: its charger's power, the live one first; charging above 50 W.
    const plugged = { ...cp, session: { guest: true }, power_w: 3000 }
    expect(guestNow([plugged], () => 50).badges.map(b => b.text)).toEqual(['Wallbox'])
    const r = guestNow([plugged], () => 7400)
    expect(r).toMatchObject({ active: true, powerW: 7400 })
    expect(r.badges.map(b => b.text)).toEqual(['Charging', 'Wallbox'])
    expect(guestNow([plugged]).powerW).toBe(3000)
  })

  it('shows solar as produced power, idle at night', () => {
    const r = solarNow({ device_id: 'pv', label: 'Roof', power_w: -3200 })
    expect(r).toMatchObject({ kind: 'solar', active: true, powerW: -3200 })
    expect(badges(r)).toEqual(['Producing'])
    expect(badges(solarNow({ device_id: 'pv', power_w: -5 }))).toEqual(['Idle'])
    expect(solarNow({ device_id: 'pv', power_w: null }).active).toBe(false)
  })

  it('shows a charger free, with a guest or charging', () => {
    const free = chargerNow({ device_id: 'wb', label: 'Wallbox', power_w: 0, available: false }, { plugged: false })
    expect(free).toMatchObject({ kind: 'charger', active: false })
    expect(badges(free)).toEqual(['Idle', 'No car plugged in'])
    const guest = chargerNow({ device_id: 'wb', power_w: 7400 }, { plugged: true, session: { guest: true } })
    expect(badges(guest)).toEqual(['Charging', 'Guest car plugged in'])
    expect(badges(chargerNow({ device_id: 'wb', power_w: 50 }))).toEqual(['Idle'])
  })

  it('shows a meter importing or exporting and a sensor with its power only', () => {
    expect(badges(meterNow({ device_id: 'g', category: 'meter', power_w: 11 }))).toEqual(['Importing'])
    expect(badges(meterNow({ device_id: 'g', category: 'meter', power_w: -11 }))).toEqual(['Exporting'])
    expect(badges(meterNow({ device_id: 'g', category: 'meter', power_w: 10 }))).toEqual(['Idle'])
    expect(badges(meterNow({ device_id: 's', category: 'sensor', power_w: 500 }))).toEqual([])
    expect(meterNow({ device_id: 's', category: 'sensor', power_w: 500 })).toMatchObject({ kind: 'meter', powerW: 500 })
  })

  it('picks the row by what a device is for', () => {
    expect(nowRow({ device_id: 'pv', power_w: -100 }, 'generation').kind).toBe('solar')
    expect(nowRow({ device_id: 'b' }, 'storage').kind).toBe('battery')
    expect(nowRow({ device_id: 'hp' }, 'heating_cooling').kind).toBe('heating')
    expect(nowRow({ device_id: 'g' }, 'metering').kind).toBe('meter')
    expect(nowRow({ device_id: 'wb', category: 'charger' }, 'mobility').kind).toBe('charger')
    expect(nowRow({ device_id: 'tv' }, 'appliance').kind).toBe('appliance')
  })

  it('adds the facts of a device as badges after what it does', () => {
    expect(factBadges({ available: true })).toEqual([])
    expect(factBadges({ available: false }).map(b => [b.text, b.tone])).toEqual([['Not responding', 'warn']])
    // A charger without a car rests: that is not a fault.
    expect(factBadges({ available: false }, { resting: true })).toEqual([])
    expect(factBadges({ available: true, control: 'observe' }).map(b => b.text)).toEqual(['Observing'])
    expect(factBadges({ controlled_by: 'plug' }, { labelOf: () => 'Aquarium plug' }).map(b => b.text))
      .toEqual(['Through Aquarium plug'])
    expect(factBadges({ is_virtual: true, calculated_from: { meters: [] } }).map(b => b.text)).toEqual(['Calculated'])
    expect(factBadges({ is_virtual: true }).map(b => b.text)).toEqual(['No meter of its own'])
    const r = applianceNow({ device_id: 'tv', power_w: 0 })
    expect(withFacts(r, [])).toBe(r)
    expect(badges(withFacts(r, factBadges({ available: false })))).toEqual(['Idle', 'Not responding'])
  })
})
