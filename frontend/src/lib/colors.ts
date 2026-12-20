// The one place that decides the colour of a group or a device.
//
// Every chart, legend, lane, tile, flow diagram and swatch asks this module;
// no view picks a group or device colour on its own (by list position, a
// palette offset or the device kind).  The palette and the configured
// colours come from the server (core/appearance: GET /api/appearance, and
// `appearance` of every status); config.yaml stores only swatch names
// (Settings → Colours, and a device's own colour in its form).
//
// A device without a colour of its own: the only device of its group (cars
// and chargers counted apart) has the group's colour; with several, each
// has a fixed colour picked by its id from the swatches no other group
// uses, so it is the same on every page and does not change when another
// device is added or removed (unless two ids pick the same swatch).
//
// Colours that mean something else (saving, loss, alerts, prices, plan and
// measured tints, intents, the fit of learned models) are not here: see
// series() and meaning() in lib/chartTheme.
import { computed, ref } from 'vue'
import { fetchAppearance } from '../api.js'
import { isDark } from '../composables/useTheme'
import { series } from './chartTheme'

export type GroupKey = 'solar' | 'battery' | 'car' | 'heating' | 'appliance' | 'home' | 'grid_import' | 'grid_export'

export interface Swatch { name: string, label: string, light: string, dark: string }
export interface ColourGroup { key: GroupKey, label: string, default: string }
export interface ColourDevice { id: string, group: GroupKey, category?: string | null, color?: string | null }
export interface Configured { groups: Partial<Record<GroupKey, string>>, devices: ColourDevice[] }
export interface Appearance { palette: Swatch[], groups: ColourGroup[], configured: Configured }

/** The groups' colours before the palette is loaded: the --series-* tokens
 *  of styles/main.css (the same as the groups' default swatches). */
const TOKEN: Record<GroupKey, [string, string]> = {
  solar: ['--series-solar', '#b86e00'],
  battery: ['--series-battery', '#2a78d6'],
  car: ['--series-car', '#1baf7a'],
  heating: ['--series-heating', '#eb6834'],
  appliance: ['--series-home', '#6250d6'],
  home: ['--series-home', '#6250d6'],
  grid_import: ['--series-import', '#e34948'],
  grid_export: ['--series-export', '#e87ba4'],
}
export const GROUP_KEYS = Object.keys(TOKEN) as GroupKey[]

/** The group of a device by its category (when the server has not named it). */
const CATEGORY_GROUP: Record<string, GroupKey> = {
  pv: 'solar', battery: 'battery', vehicle: 'car', charger: 'car', thermal_load: 'heating',
  consumer: 'appliance', switch: 'appliance', meter: 'grid_import', sensor: 'grid_import',
}
export function groupOfCategory(category: string | null | undefined): GroupKey {
  return CATEGORY_GROUP[category ?? ''] ?? 'appliance'
}

/** FNV-1a: a stable number per id, the same in every browser. */
function hash(id: string): number {
  let h = 0x811c9dc5
  for (let i = 0; i < id.length; i++) {
    h ^= id.charCodeAt(i)
    h = Math.imul(h, 0x01000193) >>> 0
  }
  return h
}

/** Devices that share a group's colour between them: cars and chargers apart. */
const peerKey = (d: ColourDevice) => (d.group === 'car' ? `car:${d.category === 'charger' ? 'charger' : 'vehicle'}` : d.group)

export interface Resolver {
  /** The swatch name of a group (configured, else its default). */
  groupSwatch(key: GroupKey): string | null
  /** The swatch name of a device (its own, automatic, or its group's). */
  deviceSwatch(id: string, group?: GroupKey): string | null
  /** The colour of a group in the current theme. */
  group(key: GroupKey): string
  /** The colour of a device in the current theme; an id that is not a
   *  configured device (the guest car, "batteries") has its *group*'s. */
  device(id: string, group?: GroupKey): string
}

/** Resolves the colours of *appearance* for the light or *dark* theme
 *  (pure: the unit tests call it; colours() is the reactive one). */
export function resolve(appearance: Appearance | null, dark: boolean,
  fallback: (key: GroupKey) => string = key => TOKEN[key][1]): Resolver {
  const palette = appearance?.palette ?? []
  const byName = new Map(palette.map(s => [s.name, s]))
  const known = (name: string | null | undefined) => (name && byName.has(name) ? name : null)
  const configured = appearance?.configured ?? { groups: {}, devices: [] }
  const defaults = new Map((appearance?.groups ?? []).map(g => [g.key, g.default]))

  const groupSwatch = (key: GroupKey) => known(configured.groups[key]) ?? known(defaults.get(key))

  // The automatic swatch of every device without its own, per set of peers.
  const auto = new Map<string, string | null>()
  const peers = new Map<string, ColourDevice[]>()
  for (const d of configured.devices) {
    const k = peerKey(d)
    peers.set(k, [...(peers.get(k) ?? []), d])
  }
  for (const list of peers.values()) {
    const own = list[0].group
    if (list.length === 1) {
      auto.set(list[0].id, null)
      continue
    }
    const taken = new Set<string>()
    for (const key of GROUP_KEYS) {
      const s = key !== own ? groupSwatch(key) : null
      if (s) taken.add(s)
    }
    for (const d of list) if (known(d.color)) taken.add(d.color!)
    let free = palette.map(s => s.name).filter(n => !taken.has(n))
    if (!free.length) free = palette.map(s => s.name)
    const used = new Set<string>()
    for (const d of list) {
      if (known(d.color) || !free.length) continue
      const start = hash(d.id) % free.length
      let pick = free[start]
      for (let i = 0; i < free.length; i++) {
        const name = free[(start + i) % free.length]
        if (!used.has(name)) { pick = name; break }
      }
      used.add(pick)
      auto.set(d.id, pick)
    }
  }
  const devices = new Map(configured.devices.map(d => [d.id, d]))

  const colourOf = (name: string | null) => {
    const s = name ? byName.get(name) : undefined
    return s ? (dark ? s.dark : s.light) : null
  }
  const deviceSwatch = (id: string, group?: GroupKey) => {
    const d = devices.get(id)
    if (!d) return group ? groupSwatch(group) : null
    return known(d.color) ?? auto.get(id) ?? groupSwatch(d.group)
  }
  const group = (key: GroupKey) => colourOf(groupSwatch(key)) ?? fallback(key)
  return {
    groupSwatch,
    deviceSwatch,
    group,
    device: (id, g) => {
      const d = devices.get(id)
      return colourOf(deviceSwatch(id, g)) ?? group(d?.group ?? g ?? 'appliance')
    },
  }
}

// ── The shared, reactive state ────────────────────────────────────────────

/** The palette and the configured colours, as the server last sent them. */
export const appearance = ref<Appearance | null>(null)

function token(name: string, fallback: string): string {
  if (typeof document === 'undefined') return fallback
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback
}

const current = computed(() => resolve(appearance.value, isDark.value, (key) => {
  void isDark.value
  return token(...TOKEN[key])
}))

/** The colours of the groups and devices now.  A computed that draws with
 *  them re-runs when the theme or a configured colour changes. */
export function colours(): Resolver {
  return current.value
}

let loading: Promise<void> | null = null
/** Loads the palette and the configured colours (once; again with *force*). */
export function loadAppearance(force = false): Promise<void> {
  if (loading && !force) return loading
  loading = (async () => {
    try {
      appearance.value = await fetchAppearance() as Appearance
    } catch {
      loading = null   // try again on the next call
    }
  })()
  return loading
}

/** The configured colours of a status (`appearance`): a change made on
 *  another display shows here without a reload. */
export function setConfigured(configured: Configured | null | undefined): void {
  if (!configured || !appearance.value) return
  if (JSON.stringify(configured) === JSON.stringify(appearance.value.configured)) return
  appearance.value = { ...appearance.value, configured }
}

/** The group colours as CSS variables (--group-solar …) for styles that
 *  draw a group (the energy flow); kept up to date with the theme. */
export function groupVariables(r: Resolver = colours()): Record<string, string> {
  return Object.fromEntries(GROUP_KEYS.map(k => [`--group-${k.replace('_', '-')}`, r.group(k)]))
}

/** The colours a chart draws with: the meanings of series() (`import` and
 *  `saving` as loss and gain and the price, `importAlt`, `neutral`, `soc`)
 *  and every group's colour (`solar`, `battery`, `car`, `heating`, `home`,
 *  `appliance`, `gridImport`, `gridExport`). */
export function chartColors(r: Resolver = colours()): Record<string, string> {
  return {
    ...series(),
    solar: r.group('solar'),
    battery: r.group('battery'),
    car: r.group('car'),
    heating: r.group('heating'),
    home: r.group('home'),
    appliance: r.group('appliance'),
    gridImport: r.group('grid_import'),
    gridExport: r.group('grid_export'),
  }
}
