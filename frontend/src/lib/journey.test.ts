import { describe, expect, it } from 'vitest'
import { dayNote, distanceText, journeyLines, reachText, type Journey } from './journey'

const base: Journey = {
  date: '2026-12-23', last: '2026-12-23', title: 'Example 380 km', multi_day: false, complete: true,
  departure: '2026-12-23T07:00:00+01:00', departure_hhmm: '07:00', departure_source: 'weekly',
  back: '2026-12-23T18:00:00+01:00', distance_km: 380, distance_source: 'title', title_distance_km: 380,
  round_trip: true, round_trip_source: 'default', covered_km: 760,
  consumption: { kwh_per_100km: 18, source: 'recent', days: 9 }, need_kwh: 136.8,
  reserve_soc_pct: 20, need_soc_pct: 197.7, target_soc_pct: 100, capped: true,
  charge_limit_soc_pct: 80, capacity_kwh: 77, day_source: 'journey',
  reach: { soc_pct: 40, kwh: 46.2, hours_needed: 4.2, hours_left: 43, max_charge_kw: 11, reachable: true },
}

describe('journey breakdown', () => {
  it('says which distance the target covers', () => {
    expect(distanceText(base)).toBe('380 km, there and back = 760 km')
    expect(distanceText({ ...base, round_trip: false })).toBe('380 km, one way')
    expect(distanceText({ ...base, distance_km: null })).toBeNull()
  })

  it('lists the numbers and where each comes from', () => {
    const lines = journeyLines(base)
    expect(lines.map(l => l.label)).toEqual(
      ['Distance', 'Consumption', 'Energy needed', 'Reserve on return', 'Target', 'Departure'])
    expect(lines[0].note).toBe('from the event title')
    expect(lines[1]).toEqual({ label: 'Consumption', value: '18.0 kWh/100 km',
      note: 'the car\'s last 9 days with an odometer' })
    expect(lines[2].value).toBe('137 kWh')
    expect(lines[4]).toEqual({ label: 'Target', value: '100 %',
      note: 'needs 198 %: charging on the way will be needed' })
  })

  it('names the consumption setting and a target above the charge limit', () => {
    const j = { ...base, distance_km: 100, covered_km: 200, need_kwh: 40, need_soc_pct: 71.9,
      target_soc_pct: 72, capped: false, charge_limit_soc_pct: 70,
      consumption: { kwh_per_100km: 20, source: 'setting', days: 0 } }
    const lines = journeyLines(j)
    expect(lines[1].note).toBe('the car\'s setting, nothing learned yet')
    expect(lines[4].note).toBe('above the 70 % charge limit: the rest is charged just before departure')
  })

  it('shows an incomplete journey without a target', () => {
    const j = { ...base, complete: false, distance_km: null, distance_source: null, covered_km: null,
      need_kwh: null, need_soc_pct: null, target_soc_pct: null, capped: false, reach: null }
    expect(journeyLines(j).map(l => l.label)).toEqual(['Distance', 'Consumption', 'Reserve on return', 'Departure'])
    expect(journeyLines(j)[0].value).toBe('missing')
    expect(reachText(j)).toBeNull()
  })

  it('says whether the target is reachable in the time left', () => {
    expect(reachText(base)).toBe('Reachable: 46 kWh from 40 % take about 4.2 h at 11 kW, 43.0 h left.')
    expect(reachText({ ...base, reach: { ...base.reach!, hours_left: 2, reachable: false } }))
      .toBe('Not reachable in time: 46 kWh from 40 % take about 4.2 h at 11 kW, only 2.0 h left.')
    expect(dayNote({ ...base, day_source: 'override' })).toMatch(/comes first/)
    expect(dayNote(base)).toBeNull()
  })
})
