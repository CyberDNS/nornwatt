// The bar at the bottom of every page: what the house does now in a few
// figures, what draws power ("Running now"), and which warnings show as a
// strip above it.  Pure functions of the live status; the bar
// (layout/StatusBar.vue) only draws them.
import type { Charger, Status, StatusDevice, Vehicle } from '../api'
import type { GroupKey } from './colors'
import { IDLE_W } from '../composables/usePowerFlow'
import { isPart } from '../composables/useLiveDevices'
import { t } from '../i18n'
import { deviceLink } from './deviceLinks'
import { fmt } from './format'
import { fmtPrice, priceScale } from './money'

export interface BarFigure {
  id: 'price' | 'house' | 'solar' | 'battery' | 'grid'
  value: string
  /** The one word below the figure. */
  word: string
  /** The group colour while the flow is active; null: plain. */
  group: GroupKey | null
}

/** 850 → "850 W", 3940 → "3.9 kW": short enough for five figures on a phone. */
export function barPower(w: number): string {
  const abs = Math.abs(w)
  return abs >= 999.5 ? `${fmt(w / 1000, 1)} kW` : `${fmt(Math.round(w))} W`
}

const sumOf = (devices: StatusDevice[], category: string) => devices
  .filter(d => d.category === category && d.power_w != null)
  .reduce((a, d) => a + (d.power_w ?? 0), 0)

/** State of charge over all batteries, by stored energy (else the mean). */
export function batterySoc(status: Status): number | null {
  const ledger = (status.ledger ?? []).filter(l => l.capacity_kwh > 0)
  if (ledger.length) {
    return ledger.reduce((a, l) => a + l.stored_energy_kwh, 0) / ledger.reduce((a, l) => a + l.capacity_kwh, 0) * 100
  }
  const socs = (status.devices ?? []).filter(d => d.category === 'battery' && d.soc_pct != null).map(d => d.soc_pct as number)
  return socs.length ? socs.reduce((a, b) => a + b, 0) / socs.length : null
}

/** Price, house, solar, batteries, grid.  A house without solar or without
 *  batteries has no place for them; without a price there is none either. */
export function barFigures(status: Status | null): BarFigure[] {
  if (!status) return []
  const devices = status.devices ?? []
  const has = (category: string) => devices.some(d => d.category === category)
  const pv = sumOf(devices, 'pv') // production is negative
  const bat = sumOf(devices, 'battery') // + charges
  const grid = status.grid_power_w ?? 0 // + import
  const out: BarFigure[] = []
  if (status.current_price_per_kwh != null) {
    out.push({ id: 'price', value: fmtPrice(status.current_price_per_kwh, priceScale().short), word: t('shell.nowBar.price'), group: null })
  }
  // Everything the house takes, cars included: what comes in from the grid
  // and the solar panels, less what goes into the batteries.
  out.push({ id: 'house', value: barPower(Math.max(grid - pv - bat, 0)), word: t('shell.nowBar.house'), group: null })
  if (has('pv')) {
    out.push({ id: 'solar', value: barPower(Math.abs(pv)), word: t('shell.nowBar.solar'), group: pv < -IDLE_W ? 'solar' : null })
  }
  if (has('battery')) {
    const n = devices.filter(d => d.category === 'battery').length
    const soc = batterySoc(status)
    if (bat > IDLE_W || bat < -IDLE_W) {
      out.push({
        id: 'battery', value: barPower(Math.abs(bat)), group: 'battery',
        word: bat > 0 ? t('shell.nowBar.toBatteries', {}, n) : t('shell.nowBar.fromBatteries', {}, n),
      })
    } else {
      out.push({
        id: 'battery', value: soc != null ? `${fmt(soc, 0)} %` : barPower(Math.abs(bat)),
        word: t('shell.nowBar.batteries', {}, n), group: null,
      })
    }
  }
  out.push({
    id: 'grid', value: barPower(Math.abs(grid)), group: null,
    word: grid < -IDLE_W ? t('shell.nowBar.toGrid') : t('shell.nowBar.fromGrid'),
  })
  return out
}

export interface RunningRow {
  id: string
  label: string
  powerW: number
  /** A consumer without a meter: the power is what its forecast expects. */
  estimated: boolean
  /** The group of a charging battery or car, for its colour; null: plain. */
  group: 'battery' | 'car' | null
  /** The id its colour is looked up by. */
  colorId: string
  /** A word beside the name: "charging". */
  note: string | null
  to: string
}

/** Below this a device does not count as running. */
export const RUNNING_MIN_W = 5

/** Every device drawing power now, the largest first: consumers, the
 *  household baseline ("Everything else"), batteries and cars that charge. */
export function runningNow(status: Status | null, vehicles: Vehicle[] = [], chargers: Charger[] = []): RunningRow[] {
  const out: RunningRow[] = []
  for (const d of status?.devices ?? []) {
    if (isPart(d) || ['pv', 'meter', 'sensor', 'vehicle'].includes(d.category ?? '')) continue
    const label = d.label ?? d.device_id
    if (d.category === 'battery') {
      const w = d.power_w ?? 0
      if (w > IDLE_W) {
        out.push({ id: d.device_id, label, powerW: w, estimated: false, group: 'battery', colorId: d.device_id,
          note: t('shell.nowBar.charging'), to: deviceLink(d) })
      }
      continue
    }
    if (d.category === 'charger') {
      const w = d.power_w ?? 0
      if (w <= IDLE_W) continue
      const car = vehicles.find(v => v.charger_id === d.device_id && v.connected !== false)
      const guest = !car && chargers.find(c => c.charger_id === d.device_id)?.session?.guest
      out.push({
        id: car ? car.vehicle_id : d.device_id,
        label: car ? car.label : guest ? t('devices.car.guest') : label,
        powerW: w, estimated: false, group: 'car', colorId: car ? car.vehicle_id : guest ? 'guest' : d.device_id,
        note: t('shell.nowBar.charging'),
        to: car ? `/cars/${encodeURIComponent(car.vehicle_id)}` : '/cars',
      })
      continue
    }
    const measured = d.power_w
    const estimated = measured == null && !!d.is_virtual && d.forecast_power_w != null
    const w = measured ?? (estimated ? d.forecast_power_w ?? 0 : 0)
    if (w <= RUNNING_MIN_W) continue
    out.push({
      id: d.device_id,
      label: d.calculated_from ? t('shell.nowBar.everythingElse') : label,
      powerW: w, estimated, group: null, colorId: d.device_id, note: null, to: deviceLink(d),
    })
  }
  return out.sort((a, b) => b.powerW - a.powerW)
}

// ── the strip above the bar ──

/** What a closed strip is remembered by: the notice and its severity, so a
 *  warning that becomes critical shows again. */
export const stripKey = (n: { id: string, tone: 'danger' | 'warning' }) => `${n.id}|${n.tone}`

/** The notices that show as a strip: those not closed yet, in their order. */
export function stripNotices<N extends { id: string, tone: 'danger' | 'warning' }>(notices: N[], closed: Set<string>): N[] {
  return notices.filter(n => !closed.has(stripKey(n)))
}
