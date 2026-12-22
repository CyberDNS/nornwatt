import type { ComputedRef, InjectionKey, Ref, WatchSource } from 'vue'
import type { ConfigDevice, ConfigEntity, ConfigFile, ConfigKind, ConfigResult, ConfigSchema, ConfigSecret, PluginInfo } from '../api'
import { ref, computed, provide, inject, watch, onUnmounted } from 'vue'
import { currency, setCurrency, withCurrencyDeep } from '../lib/money'
import { loadAppearance } from '../stores/appearance'
import { loadRegional } from '../stores/regional'
import {
  fetchConfigSchema, fetchConfigFile, fetchConfigEntities,
  validateConfigChange, saveConfigChange, deleteConfigEntry, readableError,
} from '../api'

export type Direction = 'import' | 'export'
export type PluginKind = 'device' | 'tariff' | 'forecast'
export interface TariffEntry { id: string, direction: Direction }

/** The shared state of the configuration UI (provideConfig). */
export interface ConfigContext {
  schema: Ref<ConfigSchema | null>
  file: Ref<ConfigFile | null>
  entities: Ref<ConfigEntity[]>
  error: Ref<string | null>
  devices: ComputedRef<{ id: string, label: string, category: string }[]>
  tariffs: ComputedRef<string[]>
  tariffEntries: ComputedRef<TariffEntry[]>
  tariffsOf: (direction: Direction) => string[]
  tariffOf: (deviceId: string | null, direction: Direction) => string | null
  secrets: ComputedRef<ConfigSecret[]>
  plugins: (kind: PluginKind, scope?: string) => PluginInfo[]
  pluginTitle: (kind: PluginKind, type: string) => string
  categoryTitle: (category: string) => string
  capabilityTitle: (capability: string) => string
  load: () => Promise<void>
  loadEntities: () => Promise<void>
}

const KEY: InjectionKey<ConfigContext> = Symbol('config')

export function clone<T>(v: T): T {
  return v === undefined ? v : JSON.parse(JSON.stringify(v))
}

// True for values that are left out of config.yaml.
export function isEmpty(v: unknown): boolean {
  if (v == null || v === '') return true
  if (Array.isArray(v)) return v.length === 0
  if (typeof v === 'object') return Object.keys(v).length === 0
  return false
}

// Shared state of the configuration UI: the schemas, the content of
// config.yaml and what the pickers offer (devices, tariffs, entities, secrets).
// Created once by ConfigView; every editor component reads it with useConfig().
export function provideConfig(): ConfigContext {
  const schema = ref<ConfigSchema | null>(null)
  const file = ref<ConfigFile | null>(null)
  const entities = ref<ConfigEntity[]>([])
  const error = ref<string | null>(null)

  // The schema as the server sent it: its labels name money as `{currency}`,
  // filled in with the installation's currency for the forms.
  let rawSchema: ConfigSchema | null = null
  watch(currency, () => { if (rawSchema) schema.value = withCurrencyDeep(rawSchema) })

  async function load() {
    try {
      if (!rawSchema) {
        rawSchema = await fetchConfigSchema()
        setCurrency(rawSchema.currency)
        schema.value = withCurrencyDeep(rawSchema)
      }
      file.value = await fetchConfigFile()
      error.value = null
    } catch (e) {
      error.value = readableError(e)
    }
  }
  async function loadEntities() {
    try { entities.value = await fetchConfigEntities() } catch { /* pickers work without */ }
  }

  const devices = computed(() => [...(file.value?.devices ?? []), ...(file.value?.imported ?? [])]
    .map(d => ({ id: d.id, label: d.label || d.id, category: d.category })))
  const tariffs = computed(() => (file.value?.tariffs ?? []).map(t => t.id))
  // Each tariff with its direction: 'import' (purchase) or 'export' (feed-in).
  const tariffEntries = computed(() => (file.value?.tariffs ?? [])
    .map(t => ({ id: t.id, direction: tariffDirection(t.settings) })))
  const tariffsOf = (direction: Direction) => tariffEntries.value.filter(t => t.direction === direction).map(t => t.id)
  // Which tariff a device is billed on (mirrors core/tariff_resolution.py).
  const tariffOf = (deviceId: string | null, direction: Direction) => resolveTariff(file.value?.devices ?? [], tariffEntries.value,
    deviceId, direction)
  const pluginTitle = (kind: PluginKind, type: string) => plugins(kind).find(p => p.type === type)?.title ?? type
  const categoryTitle = (category: string) => schema.value?.categories.find(c => c.category === category)?.title ?? category
  const capabilityTitle = (cap: string) => schema.value?.capabilities.find(c => c.capability === cap)?.title ?? cap
  const secrets = computed(() => file.value?.secrets ?? [])

  function plugins(kind: PluginKind, scope = ''): PluginInfo[] {
    const s = schema.value
    if (!s) return []
    const list = kind === 'tariff' ? s.tariff_plugins : kind === 'forecast' ? s.forecast_plugins : s.plugins
    return scope ? list.filter(p => !p.scopes?.length || p.scopes.includes(scope)) : list
  }

  const ctx: ConfigContext = { schema, file, entities, error, devices, tariffs, tariffEntries, tariffsOf, tariffOf, secrets, plugins,
                pluginTitle, categoryTitle, capabilityTitle, load, loadEntities }
  provide(KEY, ctx)
  return ctx
}

export const tariffDirection = (settings: Record<string, unknown> | null | undefined): Direction => (settings?.direction === 'export' ? 'export' : 'import')

// The tariff of *direction* a device is billed on: its own (an override),
// else the nearest meter's up its `metered_by` chain, else the default
// meter's (`default: true`, else the grid connection) and its chain, else the
// first tariff of that direction.  `deviceId` null: the site's.  Mirrors
// core/tariff_resolution.py.
export function resolveTariff(
  devices: ConfigDevice[], tariffs: TariffEntry[], deviceId: string | null | undefined, direction: Direction,
): string | null {
  const key = direction === 'export' ? 'export_tariff' : 'import_tariff'
  const byId = Object.fromEntries(devices.map(d => [d.id, d]))
  const meters = devices.filter(d => d.category === 'meter')
  const grid = meters.find(d => !d.metered_by)?.id ?? null
  const defaultMeter = meters.find(d => d.default)?.id ?? grid
  const chain = (id: string | null | undefined) => {
    const out: string[] = []
    for (let cur = id; cur && byId[cur] && !out.includes(cur); cur = byId[cur].metered_by) out.push(cur)
    return out
  }
  for (const id of [...chain(deviceId ?? defaultMeter), ...chain(defaultMeter)]) {
    if (byId[id][key]) return byId[id][key]
  }
  return tariffs.find(t => t.direction === direction)?.id ?? null
}

/** The configuration UI's shared state where there may be none (outside Settings). */
export function injectConfig(): ConfigContext | undefined {
  return inject(KEY, undefined)
}

/** The configuration UI's shared state; outside Settings there is none. */
export function useConfig(): ConfigContext {
  return inject(KEY) as ConfigContext
}

// Validation and saving of one change (a device, a tariff, a forecast or a
// settings section).  `value` is a getter for what would be saved.  The server
// checks it against the whole file a moment after every edit; save() writes
// config.yaml and applies it.
export interface ConfigFormOptions {
  kind: ConfigKind
  id: () => string
  /** What would be saved. */
  value: () => unknown
  create?: boolean
  ready?: () => boolean
  /** What to watch for changes instead of the value (a reactive form). */
  watchSource?: WatchSource | object
}

export type ConfigForm = ReturnType<typeof useConfigForm>

export function useConfigForm({ kind, id, value, create = false, ready = () => true, watchSource }: ConfigFormOptions) {
  const cfg = useConfig()
  const errors = ref<string[]>([])
  const checked = ref(false)
  const busy = ref(false)
  let timer: ReturnType<typeof setTimeout> | undefined
  let seq = 0

  async function check() {
    if (!ready()) { errors.value = []; checked.value = false; return }
    const mine = ++seq
    const res = await validateConfigChange(kind, id(), clone(value()), create)
    if (mine !== seq) return   // a newer check is on its way
    errors.value = res.ok ? [] : res.errors
    checked.value = true
  }
  const stop = watch(watchSource ?? value, () => {
    checked.value = false
    clearTimeout(timer)
    timer = setTimeout(check, 500)
  }, { deep: true })
  onUnmounted(() => { stop(); clearTimeout(timer) })

  async function finish<T extends ConfigResult>(res: T): Promise<T | null> {
    busy.value = false
    if (!res.ok) { errors.value = res.errors; checked.value = true; return null }
    await cfg.load()
    loadAppearance(true)   // a changed colour shows in every chart at once
    loadRegional(true)     // so do a changed region, time zone or unit
    return res
  }
  async function save() {
    busy.value = true
    clearTimeout(timer)
    return finish(await saveConfigChange(kind, id(), clone(value()), cfg.file.value?.revision, create))
  }
  async function remove() {
    busy.value = true
    return finish(await deleteConfigEntry(kind, id(), cfg.file.value?.revision ?? ''))
  }
  const canSave = computed(() => !busy.value && ready() && !(checked.value && errors.value.length))
  const valid = computed(() => ready() && checked.value && !errors.value.length)

  return { errors, checked, busy, check, save, remove, canSave, valid }
}
