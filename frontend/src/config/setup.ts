// The setup from Home Assistant's Energy dashboard: what it describes (the
// grid, solar systems, batteries: DashboardSource), the user's choices, and
// the devices and tariffs they become.
import type { DashboardSource } from '../api'
import type { Binding } from './deviceFormModel'
import { t } from '../i18n'
import { suggestId } from './deviceId'
import { newDevice } from './deviceFormModel'

/** A grid entry counts the whole house, or a part of it (a meter behind the first). */
export type GridRole = 'grid' | 'part'

export interface Choice {
  source: DashboardSource
  add: boolean
  name: string
  role: GridRole
  power: Binding | undefined
  soc: string | undefined
  capacity: number | null
  charge: number | null
  discharge: number | null
  /** Take the fixed prices of the dashboard over. */
  prices: boolean
}

/** What is set up already. */
export interface Existing {
  devices: { id: string, category: string, metered_by?: string | null }[]
  tariffs: string[]
}

const CATEGORY = { grid: 'meter', solar: 'pv', battery: 'battery' } as const
export const categoryOf = (kind: DashboardSource['kind']): 'meter' | 'pv' | 'battery' => CATEGORY[kind]

const hasPrice = (s: DashboardSource) => s.price?.import != null || s.price?.export != null
export const gridMeter = (e: Existing) => e.devices.find(d => d.category === 'meter' && !d.metered_by)?.id ?? null

/** The choices to start with: everything the dashboard has of a kind of
 *  which nothing is set up yet, as far as it can be read. */
export function startChoices(sources: DashboardSource[], existing: Existing): Choice[] {
  const count: Record<string, number> = {}
  let grid = gridMeter(existing) != null
  return sources.map((source) => {
    const n = count[source.kind] = (count[source.kind] ?? 0) + 1
    const readable = source.power != null
    // The first grid entry with a power sensor is taken as the whole house.
    const role: GridRole = source.kind === 'grid' && readable && !grid && !source.device_id ? 'grid' : 'part'
    if (role === 'grid') grid = true
    const known = existing.devices.some(d => d.category === categoryOf(source.kind))
    const name = source.name || t(`settings.setup.name.${source.kind}`)
    return {
      source, role, name: source.name || n === 1 ? name : `${name} ${n}`,
      add: !source.device_id && !known && readable && (source.kind !== 'grid' || role === 'grid'),
      power: source.power ?? undefined, soc: source.soc ?? undefined,
      capacity: source.capacity_kwh ?? null, charge: null, discharge: null,
      prices: role === 'grid' && hasPrice(source),
    }
  })
}

const read = (b: Binding | undefined) => !!(b?.entity || (b?.import_entity && b?.export_entity))

/** What a chosen entry still needs, by name. */
export function missingOf(c: Choice): string[] {
  if (!c.add) return []
  const out: string[] = []
  if (!c.name.trim()) out.push(t('settings.device.name'))
  if (!read(c.power)) out.push(t('settings.setup.power'))
  if (c.source.kind === 'battery') {
    if (!c.soc) out.push(t('settings.setup.soc'))
    if (!c.capacity) out.push(t('settings.setup.capacity'))
    if (!c.charge) out.push(t('settings.setup.charge'))
    if (!c.discharge) out.push(t('settings.setup.discharge'))
  }
  return out
}

export interface SetupChange {
  tariffs: { id: string, type: string, settings: Record<string, unknown> }[]
  devices: Record<string, unknown>[]
}

/** The entries of the chosen sources.  *initial*: what a new battery starts with. */
export function setupChange(choices: Choice[], existing: Existing, initial: Record<string, unknown>): SetupChange {
  const chosen = choices.filter(c => c.add)
  const deviceIds = existing.devices.map(d => d.id)
  const tariffIds = [...existing.tariffs]
  const take = (name: string, used: string[], fallback: string) => {
    const id = suggestId(name, used) || suggestId(fallback, used)
    used.push(id)
    return id
  }
  const tariffs: SetupChange['tariffs'] = []
  const price = (value: number | null | undefined, name: string, direction: 'import' | 'export') => {
    if (value == null) return null
    const id = take(name, tariffIds, name)
    tariffs.push({ id, type: 'flat_rate', settings: { price_per_kwh: value, ...(direction === 'export' ? { direction } : {}) } })
    return id
  }
  // The meter of the whole house first: the others are behind it.
  const order = [...chosen].sort((a, b) => rank(a) - rank(b))
  let grid = gridMeter(existing)
  const devices = order.map((c) => {
    const category = categoryOf(c.source.kind)
    const id = take(c.name, deviceIds, category)
    const isGrid = c.source.kind === 'grid' && c.role === 'grid'
    const form = {
      ...newDevice(category), id, label: c.name.trim(),
      type: category === 'battery' ? 'homeassistant_battery' : 'homeassistant_sensor',
      capabilities: { power_w: c.power!, ...(category === 'battery' ? { soc_pct: { entity: c.soc! } } : {}) },
      params: category === 'battery'
        ? { ...initial, capacity_kwh: c.capacity, max_charge_kw: c.charge, max_discharge_kw: c.discharge } : {},
      metered_by: isGrid ? null : grid,
    }
    if (isGrid) grid = id
    if (c.source.kind === 'grid' && c.prices) {
      form.import_tariff = price(c.source.price?.import, isGrid ? 'electricity' : `electricity ${id}`, 'import')
      form.export_tariff = isGrid ? price(c.source.price?.export, 'feed_in', 'export') : null
    }
    if (category === 'battery') form.control = 'observe'
    return form as unknown as Record<string, unknown>
  })
  return { tariffs, devices }
}
const rank = (c: Choice) => (c.source.kind !== 'grid' ? 2 : c.role === 'grid' ? 0 : 1)
