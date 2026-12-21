// One entry of /api/learned (the detailed form a device page gets), per kind
// of model.  The fields are the ones the UI reads; the server sends more.

import type { CycleNow } from '../cycle'
import type { PowerCurveDirection } from '../powerCurve'

/** Plotly traces and layouts as PlotlyChart takes them. */
export type Trace = Record<string, unknown>
export type Layout = Record<string, unknown>

/** The Learning tab's categories (lib/learned LEARNED_KINDS). */
export type LearnedCategory = 'consumption' | 'pv' | 'thermal' | 'storage' | 'habits' | 'power' | 'switched' | 'price'

interface LearnedBase {
  id: string
  status: string
  label?: string
  /** The device the model belongs to (none: the spot price forecast). */
  device_id?: string | null
  /** The Learning tab's category (the server adds it). */
  category?: LearnedCategory
  last_error?: string | null
  fitted_at?: string | null
}

// ── consumption forecast (no ``kind``) ──────────────────────────────────────

interface ConsumptionModelBase {
  /** Share of the day's energy per local hour, by kind of day ("weekday", "active|weekend", …). */
  shapes?: Record<string, number[]>
  mae_kwh: number
  r2: number
  n_days: number
  /** Carry-forward: the share of the last day's error the forecast keeps. */
  rho: number
  last_day?: string | null
  last_residual?: number | null
  fitted_at?: string | null
}

/** Daily energy from the outdoor temperature: a floor plus a slope beyond the base temperature. */
export interface TemperatureModel extends ConsumptionModelBase {
  mode: 'temperature'
  direction: 'heating' | 'cooling'
  base_temp: number
  floor_kwh: number
  slope_kwh_per_k: number
}

/** Daily energy as a level per kind of day. */
export interface LevelModel extends ConsumptionModelBase {
  mode: 'level'
  direction?: 'heating' | 'cooling'
  level_kwh?: { all?: number | null, weekday?: number | null, weekend?: number | null }
}

export type ConsumptionModel = TemperatureModel | LevelModel

/** A day of the training history ('used', 'outlier', 'excluded', 'no_temp'; PV: 'suspect'). */
export interface LearnedDay {
  date: string
  kwh: number
  status: string
  temp?: number | null
  model_kwh?: number | null
}

export interface ForecastPoint {
  t: string
  kw: number
}

export interface ForecastDay {
  date: string
  kwh: number
  temp?: number | null
  day_class?: string | null
  day_class_label?: string | null
  household_class?: string | null
}

/** The learned on/off cycle of a device that runs and pauses. */
export interface CycleModel {
  on_kw: number
  off_kw: number
  n_runs: number
  min_cycles: number
  n_days: number
  n_spikes: number
  spike_kw: number
  spike_max_min: number
  fade_min: number
  lengths: { kwh: number, run_min: number, pause_min: number }[]
}

interface CycleCommon {
  enabled?: boolean
  model?: CycleModel | null
}

/** ``cycle`` of a consumption forecast: the model, and whether the short-term forecast uses it now. */
export type LearnedCycle =
  | (CycleCommon & CycleNow & { used: true, at?: string | null })
  | (CycleCommon & { used: false, reason?: string | null })

/** The evaluation of one day class: whether the forecast uses it, and if not, why. */
export interface DayClassEntry {
  days?: number
  /** The days it needs before it is evaluated. */
  needed?: number
  mae_without?: number | null
  mae_with?: number | null
  used?: boolean
  /** It has an hourly shape of its own. */
  shape?: boolean
  /** 'too_few_days', 'no_improvement', 'worse_on_regular_days'. */
  reason?: string | null
}

/** ``day_types`` of a consumption forecast (lib/dayClasses reads it). */
export interface DayTypesView {
  configured?: boolean
  evaluated?: boolean
  used?: string[]
  labels?: Record<string, string>
  offset_kwh?: Record<string, number>
  classes?: Record<string, DayClassEntry>
  regular?: { days?: number, mae_without?: number | null, mae_with?: number | null }
  min_days?: number
  min_gain_kwh?: number | null
  min_gain_share?: number | null
}

export interface LearnedConsumption extends LearnedBase {
  kind?: undefined
  model: ConsumptionModel | null
  history_entity?: string | null
  own_history?: boolean
  subtract?: string[]
  temperature_entity?: string | null
  weather_entity?: string | null
  refit_interval_h?: number
  days?: LearnedDay[]
  forecast?: { points: ForecastPoint[], days: ForecastDay[] }
  cycle?: LearnedCycle | null
  day_types?: DayTypesView | null
}

// ── PV ──────────────────────────────────────────────────────────────────────

export interface PvModel {
  /** Degrees from south, negative to the east. */
  azimuth: number | null
  tilt: number
  /** kW per W/m². */
  k: number
  cap_kw: number
  mae_kwh: number
  mean_kwh: number
  n_days: number
  /** Factor per sun position; below 0.9 counts as shaded. */
  shading?: Record<string, number>
  snow_factor: number
  n_snow_hours: number
  suspect_days: string[]
  fitted_at?: string | null
}

export interface PvForecastPoint extends ForecastPoint {
  /** Before the correction by the last hour. */
  model_kw: number
  cloud?: number | null
}

export interface LearnedPv extends LearnedBase {
  kind: 'pv'
  model: PvModel | null
  history_entity?: string | null
  refit_interval_h: number
  intraday?: { measured_kw: number, model_kw: number, delta_kw: number } | null
  days?: LearnedDay[]
  forecast?: { points: PvForecastPoint[], days: ForecastDay[] }
}

// ── thermal (a device kept between two thresholds) ──────────────────────────

export interface ThermalModel {
  form?: 'ambient' | 'equilibrium' | 'constant' | string
  /** Share of the gap closed per hour. */
  a: number
  ambient_mean?: number | null
  equilibrium?: number | null
  horizon_error?: number | null
  horizon_h?: number | null
  rmse?: number | null
  windows?: number
  off_windows?: number
  on_windows?: Record<string, number>
  outliers?: number
  fitted_at?: string | null
}

export interface ThermalRates {
  drift_per_h: number | null
  running_per_h: Record<string, number | null>
  reference_value: number
  /** The "equilibrium" form only. */
  equilibrium?: number | null
  relax_per_h?: number
  drift_at?: { value: number, drift_per_h: number }[]
}

export interface StartLossMode {
  minutes: number
  kwh: number
  dead_time_min: number
  coast_min: number
  starts: number
}

/** A 15-minute window of the comparison of measured and model. */
export interface ThermalPoint {
  t: string
  value: number | null
  model: number | null
  /** Share of the window each mode ran. */
  on?: Record<string, number>
  ambient?: number | null
}

export interface LearnedThermal extends LearnedBase {
  kind: 'thermal'
  model: ThermalModel
  unit?: string
  direction?: string
  bottom_threshold: number
  top_threshold: number
  entities: { value: string, modes: Record<string, string>, ambient?: string | null }
  rates: ThermalRates
  start_loss?: { learned: boolean, reason?: string | null, modes?: Record<string, StartLossMode> } | null
  configured: { drift_per_h: number | null, running_per_h: Record<string, number | null> }
  series?: ThermalPoint[]
}

// ── battery efficiency ──────────────────────────────────────────────────────

export interface EfficiencyValues {
  charge_efficiency: number
  discharge_efficiency: number
  round_trip?: number
  self_consumption_w?: number | null
  charge_loss_w?: number | null
  discharge_loss_w?: number | null
}

/** The fit of the energy balance over the windows. */
export interface EfficiencyBalance {
  efficiency: number
  round_trip: number
  self_consumption_w: number
  charge_loss_w?: number | null
  discharge_loss_w?: number | null
  /** The efficiency was measured at the battery, not fitted here. */
  efficiency_given?: boolean
  conversion_loss_learned?: boolean
  conversion_loss_se_w?: number | null
  confident: boolean
  windows: number
  soc_windows?: number | null
  energy_windows?: number | null
  days: number
  energy_in_kwh: number
  rms_error_kwh: number
  fitted_at?: string | null
}

/** One direction measured at the battery. */
export interface MeasuredDirection {
  efficiency: number
  loss_w: number
  loss_se_w: number
  hours: number
  min_w: number
  max_w: number
  confident: boolean
}

export interface EfficiencyMeasured {
  charge?: MeasuredDirection | null
  discharge?: MeasuredDirection | null
  self_consumption_w?: number | null
  idle_hours?: number | null
}

/** A rest-to-rest window (or a month of power history without SoC). */
export interface BalanceWindow {
  start: string
  end: string
  energy_in_kwh: number
  energy_out_kwh: number
  charge_hours?: number | null
  discharge_hours?: number | null
  delta_stored_kwh?: number | null
  soc_known?: boolean
}

export interface EfficiencyPoint {
  t: string
  soc_pct: number | null
  power_w: number
}

export interface LearnedEfficiency extends LearnedBase {
  kind: 'efficiency'
  capacity_kwh: number
  standby_w: number
  configured: EfficiencyValues
  planned: EfficiencyValues
  balance: EfficiencyBalance | null
  measured?: EfficiencyMeasured | null
  soc_check?: { efficiency: number, charge_loss_w?: number | null, discharge_loss_w?: number | null,
                self_consumption_w: number } | null
  windows?: BalanceWindow[]
  series?: EfficiencyPoint[]
}

// ── driving habits ──────────────────────────────────────────────────────────

/** What is learned for one weekday, or one day type (on one weekday). */
export interface Habit {
  p50_kwh?: number | null
  p80_kwh?: number | null
  p95_kwh?: number | null
  departure?: string | null
  arrival?: string | null
  plug_in_share?: number | null
  days?: number
  /** Too few days of its own: learned from all days of its kind. */
  pooled?: boolean
  few_days?: boolean
  /** Per value, the wider level it was borrowed from ('type', 'weekday', 'kind'). */
  origin?: Record<string, string>
}

export interface HabitsModel {
  days: number
  confident: boolean
  outliers?: number
  mae_kwh?: number | null
  kwh_per_km?: number | null
  odometer_days?: number
  plug_slope?: number | null
  /** By ISO weekday (1–7). */
  weekdays?: Record<string, Habit>
  /** By day type over all weekdays, and by day type and ISO weekday. */
  types?: Record<string, Habit>
  by_type?: Record<string, Record<string, Habit>>
  fitted_at?: string | null
}

export interface HabitDay {
  day: string
  kwh: number | null
  km?: number | null
  source?: string
  outlier?: boolean
  excluded?: boolean
  day_type?: string | null
}

export interface LearnedHabits extends LearnedBase {
  kind: 'habits'
  device_id: string
  model: HabitsModel | null
  use_in_plan: boolean
  min_days: number
  settings: {
    lookahead_days: number
    reserve_soc_pct: number
    plug_in_threshold_pct: number
    need_quantile?: number
  }
  plug_examples?: { soc_pct: number, probability: number }[]
  days?: HabitDay[]
}

// ── power by SoC ────────────────────────────────────────────────────────────

export interface LearnedPowerCurve extends LearnedBase {
  kind: 'power_curve'
  device_id: string
  /** 'vehicle' for a car, else a battery. */
  device_kind: string
  in_use: boolean
  min_limited_minutes: number
  directions?: PowerCurveDirection[]
}

// ── switched load: power while on ───────────────────────────────────────────

export interface OnPowerRun {
  start: string
  end: string
  running_h: number
  median_w: number | null
}

export interface LearnedOnPower extends LearnedBase {
  kind: 'on_power'
  /** The switch whose power while on is learned. */
  switch_id?: string
  entities?: { switch?: string | null, power?: string[] }
  settle_min: number
  min_on_hours: number
  min_runs: number
  learned_w?: number | null
  configured_w?: number | null
  /** Where most of the measured power lay. */
  low_w?: number | null
  high_w?: number | null
  /** What the learned value was measured on. */
  on_hours?: number
  runs?: number
  /** What the plan uses, and where it is from: 'learned', 'configured' or 'unknown'. */
  power_w?: number | null
  source?: string
  in_use?: boolean
  recent_runs?: OnPowerRun[]
}

// ── spot price forecast (prices in EUR/MWh) ─────────────────────────────────

/** How far off the estimates were for one day ahead, measured on published days. */
export interface PriceAccuracy {
  lead: number
  days: number
  model_days?: number
  mae: number
  /** The error of repeating the last published day. */
  repeat_mae?: number | null
  mean_price: number
}

export interface PriceEstimate {
  t: string
  lead: number
  /** 'model', 'auction' (an earlier auction's prices) or 'weekly_mean'. */
  source: string
  price: number
  low: number | null
  high: number | null
}

/** A past day: its real prices per quarter hour and what was estimated per day ahead. */
export interface PriceRecentDay {
  date: string
  real: number[]
  leads?: Record<string, (number | null)[]>
}

/** Whether the last plan used the estimates (server: _spot_forecast_plan_use). */
export interface PricePlanUse {
  state: 'no_plan' | 'used' | 'weekly_mean' | string
  source?: string | null
  outlook?: boolean
  reason?: string | null
}

export interface LearnedPrice extends LearnedBase {
  kind: 'price'
  /** The bidding zone. */
  zone: string
  has_weather_model: boolean
  model: { fitted_at?: string | null, first_day?: string, last_day?: string, leads: { lead: number, mae: number, n_days: number }[] } | null
  accuracy?: PriceAccuracy[]
  plan?: PricePlanUse | null
  forecast?: { source?: string | null, published: { t: string, price: number }[], estimates: PriceEstimate[] }
  recent?: PriceRecentDay[]
}

/** One entry of /api/learned as LearnedModel shows it (the spot price forecast has a panel of its own). */
export type LearnedItem =
  | LearnedConsumption
  | LearnedPv
  | LearnedThermal
  | LearnedEfficiency
  | LearnedHabits
  | LearnedPowerCurve
  | LearnedOnPower

/** Any entry of /api/learned: a device's model, or the spot price forecast. */
export type LearnedEntry = LearnedItem | LearnedPrice

/** Whether an entry is a device's model (what LearnedModel shows). */
export const isDeviceModel = (entry: LearnedEntry): entry is LearnedItem => entry.kind !== 'price'
