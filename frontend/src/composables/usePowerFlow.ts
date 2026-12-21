// The house's live power flow, derived from the status snapshot.
// Load convention: consumption positive, production negative; grid positive = import.
import type { Ref } from 'vue'
import type { Status } from '../api'
import { computed } from 'vue'
import { purposeOf } from '../lib/purposes'

export const IDLE_W = 10 // below this magnitude a flow is shown as idle

export type FlowTone = 'ok' | 'bad' | 'accent' | 'muted'

export interface FlowTile {
  id: 'solar' | 'grid' | 'battery' | 'ev' | 'heating' | 'home'
  label: string
  w: number
  dir: string
  tone: FlowTone
}

export function usePowerFlow(status: Ref<Status | null>) {
  const devices = computed(() => status.value?.devices ?? [])
  const categories = computed(() => new Set(devices.value.map(d => d.category).filter((c): c is string => !!c)))

  const purposes = computed(() => new Set(devices.value.map(purposeOf)))

  const tiles = computed<FlowTile[]>(() => {
    const s = status.value
    if (!s || !categories.value.size) return [] // no status yet, or a backend without category info
    const sum = (category: string) => devices.value
      .filter(d => d.category === category && d.power_w != null)
      .reduce((a, d) => a + (d.power_w ?? 0), 0)

    const pv = sum('pv')
    const bat = sum('battery')
    const ev = sum('charger')
    const grid = s.grid_power_w ?? 0
    // Heating and cooling with a meter of its own.  A switch that executes
    // another device's plan is part of that device, not a load of its own.
    const heaters = devices.value.filter(d => purposeOf(d) === 'heating_cooling'
      && !(d.category === 'switch' && (d.controls?.length ?? 0) > 0))
    const heating = Math.max(heaters.reduce((a, d) => a + Math.max(d.power_w ?? 0, 0), 0), 0)
    // The household is what the measured groups leave of the consumption.
    const consumed = Math.max(grid - pv - bat - ev, 0)
    const shownHeating = Math.min(heating, consumed)
    const home = consumed - shownHeating

    const out: FlowTile[] = [
      { id: 'solar', label: 'Solar', w: Math.abs(pv),
        dir: pv < -IDLE_W ? 'producing' : 'idle', tone: pv < -IDLE_W ? 'ok' : 'muted' },
      { id: 'grid', label: 'Grid', w: Math.abs(grid),
        dir: grid > IDLE_W ? 'importing' : grid < -IDLE_W ? 'exporting' : 'idle',
        tone: grid > IDLE_W ? 'bad' : grid < -IDLE_W ? 'ok' : 'muted' },
    ]
    if (categories.value.has('battery')) {
      out.push({ id: 'battery', label: 'Battery', w: Math.abs(bat),
        dir: bat > IDLE_W ? 'charging' : bat < -IDLE_W ? 'discharging' : 'idle',
        tone: bat > IDLE_W ? 'ok' : bat < -IDLE_W ? 'accent' : 'muted' })
    }
    if (categories.value.has('charger')) {
      out.push({ id: 'ev', label: 'Cars', w: Math.abs(ev),
        dir: ev > IDLE_W ? 'charging' : 'idle', tone: ev > IDLE_W ? 'ok' : 'muted' })
    }
    if (heaters.length) {
      out.push({ id: 'heating', label: 'Heating & cooling', w: shownHeating,
        dir: shownHeating > IDLE_W ? 'running' : 'idle', tone: 'muted' })
    }
    out.push({ id: 'home', label: heaters.length ? 'Household' : 'Home', w: home, dir: 'consuming', tone: 'muted' })
    return out
  })

  /** State of charge over all batteries, by stored energy. */
  const batterySocPct = computed<number | null>(() => {
    const ledger = (status.value?.ledger ?? []).filter(l => l.capacity_kwh > 0)
    if (ledger.length) {
      const stored = ledger.reduce((a, l) => a + l.stored_energy_kwh, 0)
      const capacity = ledger.reduce((a, l) => a + l.capacity_kwh, 0)
      return (stored / capacity) * 100
    }
    const socs = devices.value.filter(d => d.category === 'battery' && d.soc_pct != null).map(d => d.soc_pct as number)
    return socs.length ? socs.reduce((a, b) => a + b, 0) / socs.length : null
  })

  return { devices, categories, purposes, tiles, batterySocPct }
}
