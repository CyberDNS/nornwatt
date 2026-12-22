// The house's live power flow, derived from the status snapshot.
// Load convention: consumption positive, production negative; grid positive = import.
import type { Ref } from 'vue'
import type { Status } from '../api'
import { computed } from 'vue'
import { t } from '../i18n'
import { purposeOf } from '../lib/purposes'

export const IDLE_W = 10 // below this magnitude a flow is shown as idle

export type FlowTone = 'ok' | 'bad' | 'accent' | 'muted'

/** Which way the power of a tile flows. */
export type FlowDir = 'producing' | 'importing' | 'exporting' | 'charging' | 'discharging' | 'running' | 'consuming' | 'idle'

/** The words for a direction ("charging"). */
export function flowDirText(dir: FlowDir): string {
  return {
    producing: t('home.flow.state.producing'),
    importing: t('home.flow.state.importing'),
    exporting: t('home.flow.state.exporting'),
    charging: t('home.flow.state.charging'),
    discharging: t('home.flow.state.discharging'),
    running: t('home.flow.state.running'),
    consuming: t('home.flow.state.consuming'),
    idle: t('home.flow.state.idle'),
  }[dir]
}

export interface FlowTile {
  id: 'solar' | 'grid' | 'battery' | 'ev' | 'heating' | 'home'
  label: string
  w: number
  dir: FlowDir
  /** The direction in words. */
  dirText: string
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

    const out: Omit<FlowTile, 'dirText'>[] = [
      { id: 'solar', label: t('home.flow.tile.solar'), w: Math.abs(pv),
        dir: pv < -IDLE_W ? 'producing' : 'idle', tone: pv < -IDLE_W ? 'ok' : 'muted' },
      { id: 'grid', label: t('home.flow.tile.grid'), w: Math.abs(grid),
        dir: grid > IDLE_W ? 'importing' : grid < -IDLE_W ? 'exporting' : 'idle',
        tone: grid > IDLE_W ? 'bad' : grid < -IDLE_W ? 'ok' : 'muted' },
    ]
    if (categories.value.has('battery')) {
      out.push({ id: 'battery', label: t('home.flow.tile.battery'), w: Math.abs(bat),
        dir: bat > IDLE_W ? 'charging' : bat < -IDLE_W ? 'discharging' : 'idle',
        tone: bat > IDLE_W ? 'ok' : bat < -IDLE_W ? 'accent' : 'muted' })
    }
    if (categories.value.has('charger')) {
      out.push({ id: 'ev', label: t('home.flow.tile.cars'), w: Math.abs(ev),
        dir: ev > IDLE_W ? 'charging' : 'idle', tone: ev > IDLE_W ? 'ok' : 'muted' })
    }
    if (heaters.length) {
      out.push({ id: 'heating', label: t('home.flow.tile.heating'), w: shownHeating,
        dir: shownHeating > IDLE_W ? 'running' : 'idle', tone: 'muted' })
    }
    out.push({ id: 'home', label: heaters.length ? t('home.flow.tile.household') : t('home.flow.tile.home'), w: home, dir: 'consuming', tone: 'muted' })
    return out.map(tile => ({ ...tile, dirText: flowDirText(tile.dir) }))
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
