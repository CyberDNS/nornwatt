// What the server answers, as the UI reads it.  The fields are the ones the
// pages use (server: src/nornwatt/server/*_api.py); an answer can carry more.
import type { AlertSummary } from '../lib/alerts'
import type { Configured } from '../lib/colors'
import type { Flow, FlowNode } from '../lib/energyFlows'
import type { ExpectedSession, NotExpected } from '../lib/expected'
import type { Journey } from '../lib/journey'
import type { LearnedEntry, LearnedItem, LearnedPrice } from '../lib/learned/types'
import type { Figure, FigureState, Group, Lane } from '../lib/savings'

export type { LearnedEntry, LearnedItem, LearnedPrice }

// ── status (/api/status, the stream) ────────────────────────────────────────

export type ControlMode = 'observe' | 'active'

export interface StatusDevice {
  device_id: string
  label?: string
  category?: string | null
  power_w?: number | null
  soc_pct?: number | null
  available?: boolean
  /** Observe mode (#134): 'observe' when every device in control_targets is observed. */
  control?: ControlMode | null
  /** The controlled devices whose observe/active switch concerns this device:
   *  itself, the thermal load a switch executes, the charger of a car. */
  control_targets?: string[]
  /** What the device is for (lib/purposes.ts). */
  purpose?: string | null
  /** The switch that executes this device's plan. */
  controlled_by?: string | null
  /** The devices whose plan this switch executes. */
  controls?: string[]
  /** A consumer without a meter of its own. */
  is_virtual?: boolean
  /** What such a consumer is expected to draw right now (its forecast), W. */
  forecast_power_w?: number | null
  /** Such a consumer with only an energy meter whose forecast is not learned yet. */
  learning?: boolean
  /** The household baseline: the devices its power is calculated from
   *  (meters + solar − batteries − the loads taken off). */
  calculated_from?: { meters: string[], solar: string[], batteries: string[], taken_off: string[] } | null
  /** A power sensor of the switch's Home Assistant device that is not bound. */
  unbound_power_sensor?: string | null
}

export interface LedgerEntry {
  device_id: string
  stored_energy_kwh: number
  capacity_kwh: number
  cost_basis_per_kwh: number
  /** What the energy in the battery cost to store (the savings' ledger). */
  paid_per_kwh?: number | null
  /** Wear per stored kWh: the share of capacity lost over the rated cycles. */
  wear_per_kwh?: number
  /** What a grid trade must gain per stored kWh before it is planned (no cost). */
  trade_margin_per_kwh?: number
}

export interface FailSafeEvent {
  at: string
  kind: 'released' | 'taken_over'
  reason: string
  detail?: string
}

/** Fail-safe state (core/failsafe.py): devices released to their own operation. */
export interface FailSafeStatus {
  released: boolean
  reason?: string | null
  reason_text?: string | null
  detail?: string
  since?: string | null
  events?: FailSafeEvent[]
}

/** running, or waiting for a working config.yaml (nothing is planned or controlled). */
export interface ConfigurationState {
  state: 'running' | 'configuration_needed'
  problems: string[]
  devices: number
  /** What is still missing for a good plan (core/setup_checklist). */
  missing?: string[]
  homeassistant: { source: 'supervisor' | 'config', label: string } | null
}

/** Power-dependent grid charges: the running 15-minute interval and the month's peak. */
export interface PowerChargeStatus {
  interval_start: string
  interval_import_kwh: number
  interval_average_kw: number | null
  month: string
  month_peak_kw: number
  month_peak_at: string | null
  /** Average import an interval may have without any power charge. */
  free_kw: number | null
  thresholds: { threshold_kw: number, excess_per_kwh: number }[]
  peaks: { price_per_kw_month: number, minimum_kw: number }[]
  allowed_import_w: number | null
  planned_import_kw: number | null
  /** Devices held back by the power charges → their setpoint (W). */
  curtailed: Record<string, number>
}

/** The setpoint last sent to a device. */
export interface Setpoint {
  device_id: string
  [key: string]: unknown
}

export interface Status {
  timestamp: string
  /** The installation's currency (ISO 4217); absent: EUR. */
  currency?: string
  configuration?: ConfigurationState
  planning?: boolean
  dry_run?: boolean
  failsafe?: FailSafeStatus
  /** Active alerts of the health checks (#67). */
  alerts?: AlertSummary
  grid_power_w?: number | null
  current_price_per_kwh?: number | null
  pv_opportunity_price_per_kwh?: number | null
  devices?: StatusDevice[]
  setpoints?: Setpoint[]
  /** 'observe' | 'active' per device Nornwatt commands (#134). */
  control?: Record<string, ControlMode>
  ledger?: LedgerEntry[]
  power_charges?: PowerChargeStatus | null
  /** The configured colours (lib/colors). */
  appearance?: Configured | null
  [key: string]: unknown
}

export interface VersionInfo {
  /** As shown to users: "0.2.0" or "0.2.1-dev.20261129153012" (the add-on version). */
  version: string
  release: string
  channel: string | null
  commit: string | null
}

// ── the plan (/api/plan, /api/controllable) ─────────────────────────────────

export interface Plan {
  created_at?: string | null
  step_minutes?: number
  [key: string]: unknown
}

/** One step of a device's plan. */
export interface PlanStep {
  ts: string
  /** run, charge_from_grid, charge_from_pv, discharge, idle … (lib/deviceNow modeName). */
  mode: string
  planned_kw: number | null
  /** The charge level at the end of the step (battery, car). */
  soc_pct?: number | null
  /** A threshold device's expected value at the end of the step. */
  predicted_value?: number | null
  /** Why the plan does it. */
  reason?: string | null
  /** The import price of the step (cars). */
  price?: number | null
}

export interface DevicePlan {
  current_mode: string | null
  current_reason?: string | null
  steps: PlanStep[]
  next_change?: { mode: string, in_minutes: number | null, [key: string]: unknown } | null
}

/** A device Nornwatt plans (an entry of /api/controllable): a car, a
 *  battery or a heating / cooling device, each with the fields of its kind. */
export interface ControllableDevice {
  device_id: string
  label: string
  category: 'vehicle' | 'battery' | 'thermal_load' | string
  power_w?: number | null
  plan: DevicePlan
  // a car
  vehicle_id?: string
  charger_id?: string | null
  connected?: boolean
  expected?: ExpectedSession | null
  not_expected?: NotExpected | null
  // a car or a battery
  capacity_kwh?: number
  soc_pct?: number | null
  // a battery
  max_charge_kw?: number
  max_discharge_kw?: number
  min_soc_pct?: number
  max_soc_pct?: number
  // a heating or cooling device
  unit?: string | null
  bottom_threshold?: number | null
  top_threshold?: number | null
  /** What running it does to its value: 'increases' (heating) or 'reduces' (cooling). */
  direction?: string | null
  rated_power_kw?: number | null
  current_value?: number | null
  /** What the device is for, when the server names it (lib/purposes). */
  purpose?: string | null
}

export interface ControllableResponse { devices: ControllableDevice[] }

// ── cars and chargers (/api/vehicles, /api/chargers) ────────────────────────

/** One of a car's next days (assets/loader.upcoming_days). */
export interface EvDay {
  date: string
  weekday: number
  source: 'weekly' | 'day_type' | 'journey' | 'override' | 'skip' | 'none'
  target_soc_pct: number | null
  target_by: string | null
  deadline_utc: string | null
  passed: boolean
  day_type?: { type: string, label?: string, source?: string, detail?: string | null, [key: string]: unknown } | null
  away?: boolean
  journey?: Journey | null
}

export interface VehicleGoal {
  target_soc_pct: number
  target_by: string
  phase1_kwh: number
  phase2_kwh: number
  phase2_start: string
  /** What the plan expects the car to have at target_by (null: not reached yet). */
  expected_soc_pct: number | null
}

/** What the learned driving habits add to the last plan. */
export interface VehicleHabits {
  /** Energy beyond the target, charged ahead for the next days. */
  ahead?: { soc_pct: number, [key: string]: unknown } | null
  /** The days after the next target the plan follows the car over. */
  journey?: { trips?: { use_kwh: number }[], targets?: unknown[], reserve_soc_pct: number } | null
  expected?: ExpectedSession | null
  [key: string]: unknown
}

/** Where a car (or the guest) charges: at the charger it is plugged in at,
 *  the one selected for its next plug-in, its default one, or its default
 *  one taken by another car (`by`). */
export interface ChargerStatus {
  charger_id: string | null
  state: 'plugged' | 'selected' | 'default' | 'taken' | 'none' | string
  label?: string | null
  plugged?: boolean
  by?: string | null
  by_label?: string | null
}

export interface Vehicle {
  vehicle_id: string
  label: string
  /** The charger the car is plugged in at right now. */
  charger_id?: string | null
  charger_label?: string | null
  session_since?: string | null
  connected?: boolean
  /** Its charger's measured power (W) while it has its session there; null while away. */
  power_w?: number | null
  soc_pct?: number | null
  soc_estimated?: boolean
  soc_reported_pct?: number | null
  soc_reported_at?: string | null
  range_km?: number | null
  car_plugged?: boolean | null
  charger_status?: ChargerStatus | null
  location_home?: boolean | null
  charge_limit_soc_pct?: number
  max_charge_kw?: number
  goal?: VehicleGoal | null
  force_charge?: { target_soc_pct: number | null } | null
  habits?: VehicleHabits | null
  expected?: ExpectedSession | null
  not_expected?: NotExpected | null
  next_days?: EvDay[]
  journeys?: Journey[]
  disabled?: boolean
  [key: string]: unknown
}

export interface Charger {
  charger_id: string
  label: string
  plugged?: boolean
  power_w?: number | null
  default_vehicle?: string | null
  /** Pre-selected for the next plug-in: a vehicle id, "guest", or null. */
  next_vehicle?: string | null
  /** How a guest car charges here: "pv_only" or "instant". */
  guest_mode?: string | null
  session?: { vehicle_id?: string | null, guest?: boolean, since?: string, source?: string } | null
  vehicles?: { vehicle_id: string, label: string }[]
  [key: string]: unknown
}

export interface EvWeeklyTarget { weekday: number, enabled: boolean, target_soc_pct: number, target_by: string }
export interface EvDayOverride { date: string, skip: boolean, target_soc_pct: number | null, target_by: string | null }
/** A car's charge target on the days of one day type (core/day_types.DayTypeTarget). */
export interface EvDayTypeTarget {
  day_type: string
  label?: string
  /** 'weekly' (the weekly plan), 'none' (no deadline) or 'target' (its own). */
  mode: string
  target_soc_pct?: number | null
  target_by?: string | null
}

/** A car's charge plan (/api/vehicles/{id}/plan). */
export interface EvPlan {
  vehicle_id: string
  timezone: string
  weekly: EvWeeklyTarget[]
  overrides: EvDayOverride[]
  days: EvDay[]
  day_type_targets: EvDayTypeTarget[]
}

/** The answer of a call that only changes something. */
export interface Ok { status: string, [key: string]: unknown }

// ── savings (/api/savings…) ─────────────────────────────────────────────────

export interface SavingsTotals {
  real_cost?: number | null
  /** Battery wear of the real house and of the one without Nornwatt (in the currency). */
  real_wear?: number
  uncontrolled_wear?: number
  saved?: number | null
  open?: number
  [key: string]: unknown
}

/** Realized and planned saving of one local day. */
export interface SavingsDay {
  date: string
  saved?: number | null
  planned?: number | null
  day_ahead?: number | null
  [key: string]: unknown
}

export interface ProjectedSavings {
  observed: string[]
  since: string
  /** Since the first projected slot: ``real`` is the saving, ``components`` per group. */
  all_time: { real: number, components: Record<string, number>, hours: number }
}

export interface SavingsResponse {
  start: string
  end: string
  totals: SavingsTotals
  figures: Figure[]
  /** The figure of the requested days (null for a window of hours). */
  window: Figure | null
  days: SavingsDay[]
  /** Slots recomputed after the baseline changed, or null. */
  recomputed: { from: string, to: string, at?: string, [key: string]: unknown } | null
  groups: Group[]
  /** The comparison profile the figures are of, and its first recorded slot. */
  profile: number | null
  since: string | null
  projected: ProjectedSavings | null
  [key: string]: unknown
}

export interface SavingsSlotsResponse {
  totals?: SavingsTotals
  [key: string]: unknown
}

export interface SavingsTimelineResponse {
  start: string
  now: string
  days: number
  step_minutes: number
  t: string[]
  saved: number[]
  price: (number | null)[]
  plan: { t: string[], price: (number | null)[] }
  lanes: Lane[]
  /** The comparison profile's first recorded slot: no data before it. */
  since?: string | null
  /** Whether the range's saved line has a measurement behind it. */
  state?: FigureState
}

// ── energy (/api/energy, /api/devices/energy) ───────────────────────────────

/** Grid energy on one tariff over the period. */
export interface TariffUse {
  tariff_id: string
  label: string
  default: boolean
  /** Loads billed on this tariff apart from the house. */
  devices: string[]
  import_kwh: number
  cost: number | null
}

export interface EnergyResponse {
  totals: { solar_kwh: number, import_kwh: number, export_kwh: number, used_kwh: number, [key: string]: unknown }
  series?: unknown[]
  tariffs?: TariffUse[]
  /** The flows between sources, storage and sinks (lib/energyFlows). */
  nodes?: FlowNode[]
  flows?: Flow[]
  /** '1h' when the period is old enough to be hourly only. */
  resolution?: string
  [key: string]: unknown
}

// ── configuration (/api/config/…) ───────────────────────────────────────────

/** A setting as the forms read it (core/param_spec.ParamSpec.to_dict). */
export interface ParamSpec {
  kind?: 'float' | 'int' | 'bool' | 'str' | 'list' | 'dict' | string
  label?: string
  description?: string
  required?: boolean
  default?: unknown
  choices?: string[]
  choice_labels?: Record<string, string>
  choice_help?: Record<string, string>
  minimum?: number | null
  maximum?: number | null
  /** A number's unit in config.yaml (°C, °C/h, km, kWh/100 km); shown in the installation's. */
  unit?: string
  /** The sibling setting that holds the unit in place of °C. */
  unit_key?: string
  secret?: boolean
  entity?: boolean
  ref?: string[]
  advanced?: boolean
  /** The card of the device page it is on: control, costs, learning; none: the device itself. */
  group?: string
  /** What a new entry starts with. */
  initial?: unknown
  legacy?: boolean
  hidden?: boolean
  restart?: boolean
  widget?: string
  when?: Record<string, unknown>
  items?: ParamSpec
  fields?: Record<string, ParamSpec>
  values?: ParamSpec
  [key: string]: unknown
}

export type Specs = Record<string, ParamSpec>

export interface PluginInfo {
  type: string
  title: string
  description?: string
  categories: string[]
  scopes?: string[]
  legacy?: boolean
  settings?: Specs
  /** The capabilities the plugin delivers itself, and those that can be bound. */
  provides?: string[]
  bindable?: string[]
  /** The keys of a binding: the same for every capability, or per capability. */
  binding?: Specs
  bindings?: Record<string, Specs>
  [key: string]: unknown
}

export interface CategorySchema {
  category: string
  title: string
  description?: string
  required_capabilities: string[]
  optional_capabilities: string[]
  /** The power values that go both ways: they may come from one entity per direction. */
  two_way?: string[]
  /** Connection (metered_by …) → the categories it may point to. */
  connections: Record<string, string[]>
  params: Specs
  [key: string]: unknown
}

export interface SectionSchema {
  name: string
  title: string
  description?: string
  fields: Specs
  [key: string]: unknown
}

/** A ready-made device for a common integration (core/presets.py). */
export interface DevicePreset {
  id: string
  category: string
  title: string
  description?: string
  integration?: string
  url?: string
  verified?: boolean
  /** What the user fills in (an entity prefix …), by name. */
  variables?: Record<string, { label: string, example?: string }>
  /** The device, with {variable} placeholders. */
  device: Record<string, unknown>
}

/** A section whose entries are configured through plugins (tariffs, forecasts). */
export interface CollectionSchema {
  name: 'tariffs' | 'forecasts'
  plugin_kind: 'tariff' | 'forecast'
  scope?: string
  description?: string
  /** Settings every entry accepts, whatever its type. */
  common?: Specs
  [key: string]: unknown
}

/** Everything the config UI builds its forms from (/api/config/schema). */
export interface ConfigSchema {
  /** The installation's currency (ISO 4217); labels name it `{currency}`. */
  currency?: string
  categories: CategorySchema[]
  capabilities: { capability: string, title: string }[]
  plugins: PluginInfo[]
  tariff_plugins: PluginInfo[]
  forecast_plugins: PluginInfo[]
  sections: SectionSchema[]
  collections: CollectionSchema[]
  learning: Record<string, unknown>
  learning_kinds: Record<string, string>
  history_fields: Record<string, Record<string, { label: string, specs: Specs }>>
  model_keys: string[]
  controlled_categories: string[]
  presets: DevicePreset[]
  /** The spec of a device's own colour. */
  device_color?: ParamSpec
  /** What amounts in euros are multiplied by in the installation's currency. */
  money_scale?: number
  [key: string]: unknown
}

/** A device of config.yaml in form shape (config/store.entry_to_form). */
export interface ConfigDevice {
  id: string
  label?: string
  category: string
  type?: string | null
  metered_by?: string | null
  controlled_by?: string | null
  included_in?: string | null
  default?: boolean
  params?: Record<string, unknown>
  import_tariff?: string | null
  export_tariff?: string | null
  imported?: boolean
  [key: string]: unknown
}

/** A tariff or a forecast of config.yaml. */
export interface ConfigEntry {
  id: string
  type: string | null
  settings: Record<string, unknown>
}

export interface ConfigSecret { name: string, used_by: string[], from_env: boolean, defined: boolean }

/** config.yaml in structured form, without any secret value (/api/config/file). */
export interface ConfigFile {
  revision: string
  configuration: ConfigurationState
  /** The configured connections (backends) and whether each is up. */
  connections?: Record<string, boolean>
  pending_reload: boolean
  devices: ConfigDevice[]
  imported: ConfigDevice[]
  tariffs: ConfigEntry[]
  forecasts: ConfigEntry[]
  sections: Record<string, Record<string, unknown>>
  secrets: ConfigSecret[]
}

/** A Home Assistant entity, for the entity pickers. */
export interface ConfigEntity {
  entity_id: string
  name?: string | null
  state?: string | null
  unit?: string | null
  domain?: string
  device_class?: string | null
  /** The Home Assistant device it belongs to. */
  device?: string | null
  [key: string]: unknown
}

/** An individual device of Home Assistant's Energy dashboard, and what Nornwatt does with it. */
export interface DashboardEntry {
  /** Its energy sensor. */
  stat: string
  power: string | null
  name: string
  /** What the lists of `energy_dashboard:` may call it (lower case). */
  keys: string[]
  use: 'appliance' | 'heating_cooling' | 'left_out' | 'own'
  device_id: string | null
  /** What runs of it: read from its power sensor, estimated from its energy
   *  meter, still learning that estimate, left out, set up as another device,
   *  only a meter while learning is off, or not running yet. */
  state: DashboardState
}

export type DashboardState = 'measured' | 'estimated' | 'learning' | 'left_out' | 'own' | 'no_learning' | 'pending'

/** The Energy dashboard as the settings page shows it (/api/config/energy_dashboard). */
export interface EnergyDashboard {
  available: boolean
  /** The dashboard could be read just now (else: the copy read last). */
  live: boolean
  /** Which copy the running devices were made from. */
  status: { fresh: boolean, problem: 'unreachable' | 'empty' | null, read_at: string | null }
  entries: DashboardEntry[]
  sources: DashboardSource[]
}

/** What fetching the Energy dashboard now came to (POST /api/config/energy_dashboard/sync). */
export interface DashboardSync {
  reachable: boolean
  enabled: boolean
  /** Home Assistant answered without devices (not believed at once). */
  empty?: boolean
  applied?: boolean
  new?: string[]
  /** Estimated before, measured now. */
  measured?: string[]
  changed?: string[]
  gone?: string[]
  not_used?: { name: string, reason: 'own' | 'no_learning', device_id: string | null }[]
}

/** The grid, a solar system or a battery of the Energy dashboard, as far as it describes it. */
export interface DashboardSource {
  key: string
  kind: 'grid' | 'solar' | 'battery'
  name: string | null
  /** The name of its first sensor in Home Assistant. */
  sensor?: string | null
  /** Its power_w binding, in Nornwatt's sign; null: no sensor is known. */
  power: { entity?: string, invert_sign?: boolean, import_entity?: string, export_entity?: string } | null
  /** The device that already reads one of its sensors. */
  device_id: string | null
  /** That device runs without a power sensor, and the dashboard has one. */
  power_missing?: boolean
  soc?: string | null
  capacity_kwh?: number | null
  price?: { import: number | null, import_entity: string | null, export: number | null, export_entity: string | null }
}

/** What a power sensor shows now and on average in the last week (/api/config/sensor). */
export interface SensorCheck { entity: string, value_w: number | null, mean_w: number | null }

export type ConfigKind = 'devices' | 'tariffs' | 'forecasts' | 'section'

/** Whether config.yaml on disk differs from what is running (/api/config/state). */
export interface ConfigState {
  revision: string
  pending_reload: boolean
  configuration: ConfigurationState
}

// ── day types and calendars (/api/calendar…) ────────────────────────────────

export interface DayTypeInfo { type: string, label: string }

/** A calendar event that set a day type. */
export interface CalendarMatch {
  calendar: string
  title: string
  start?: string | null
  /** The index of the rule in the `calendars:` section. */
  rule: number
  car?: string | null
  [key: string]: unknown
}

/** One day of one owner: its day type and where it came from. */
export interface CalendarDay {
  date: string
  type: string | null
  label: string | null
  /** manual, calendar, holiday, default, household, people. */
  source: string | null
  detail?: string | null
  /** The calendar event the day type came from, and the rule that matched it. */
  calendar?: CalendarMatch | null
  /** Other events of the day that matched a rule. */
  also?: (CalendarMatch & { label?: string })[]
  manual?: string | null
  holiday?: string | null
  /** The car the day applies to, and the one picked by hand. */
  car?: string | null
  car_picked?: string | null
  [key: string]: unknown
}

export interface CalendarOwner {
  owner: string
  kind: 'person' | 'household' | 'car'
  id: string
  label: string
  working_weekdays?: number[]
  holiday_country?: string | null
  holiday_region?: string | null
  cars?: string[]
  people?: string[]
  days: CalendarDay[]
}

export interface CalendarResponse {
  today: string
  start: string
  end: string
  day_types: DayTypeInfo[]
  owners: CalendarOwner[]
  /** Calendar entity → its name. */
  calendars: Record<string, string>
  cars: { id: string, label: string }[]
  [key: string]: unknown
}

/** A Home Assistant calendar as the setup page lists it (server/calendars.py). */
export interface CalendarInfo {
  entity: string
  name: string
  /** It is one of the configured sources, and whose it is. */
  selected?: boolean
  owner?: string | null
  in_home_assistant?: boolean
  /** How its last read went. */
  status?: { last_ok?: string | null, error?: string | null, error_at?: string | null }
}

/** What the calendar setup page needs (/api/calendar/sources). */
export interface CalendarSourcesResponse {
  /** Home Assistant is reachable. */
  connected?: boolean
  calendars: CalendarInfo[]
  owners: { owner: string, id: string, label: string }[]
  cars: { id: string, label: string }[]
  day_types: DayTypeInfo[]
  [key: string]: unknown
}

// ── support and backup ──────────────────────────────────────────────────────

export interface SupportSection { id: string, title: string, description: string }

export interface SupportInfo {
  sections: SupportSection[]
  max_window_hours: number
  log_levels: string[]
  logs_since: string | null
  recipient: string
  version: { version: string }
  install_type: string
  issue_url: string
  issue_template: string
}

export interface SupportPreviewFile { name: string, size: number, text: string | null, truncated: boolean }
