import type { CycleNow } from '../cycle'
import type { PlotTrace } from '../plotly'
import type { ExpectedSession, NotExpected } from '../expected'
// The timeline of one device (/api/devices/{id}/timeline): what was measured,
// what the plan does next and what its outlook expects, in segments whose
// rows carry every value on the segment's own time steps.  A group of devices
// (/api/timeline/group) comes as the same per device (without the price) and
// as the group's: the summed power with each device's part, and the price.

export type TimelineView = 'short' | 'mid' | 'long'

/** A part of time in the data. */
export type SegmentKind = 'past' | 'plan' | 'outlook'

/** How a series looks: by the part of time it shows. */
export type Look = 'measured' | 'intended' | 'plan' | 'outlook'

/** Where a price comes from: paid, published day-ahead, or estimated. */
export type PriceSource = 'actual' | 'day_ahead' | 'estimated'

/** How the estimated prices were made: the learned price forecast, the mean
 *  of the last week (until the forecast is fitted, or without one), or the
 *  last day repeated. */
export type PriceEstimate = 'spot_forecast' | 'spot_weekly_mean' | 'weekly_mean' | 'daily_repeat'

/** The vertical axis a series is drawn on. */
export type Axis = 'kw' | 'pct' | 'value' | 'price'

/** The values a row can carry (``columns`` names those that have data). */
export type Column = 'kw' | 'in_kwh' | 'out_kwh' | 'soc_pct' | 'car_soc_pct' | 'value' | 'intended_kw'
  | 'pv_forecast_kw' | 'forecast_kw' | 'cycle_hold' | 'cycle_on' | 'price' | HouseColumn

/** The values of the house timeline (/api/timeline/house): power, and in
 *  the long view energy per day. */
export type HouseColumn = 'solar_kw' | 'household_kw' | 'heating_cooling_kw' | 'mobility_kw' | 'battery_kw'
  | 'import_kw' | 'export_kw'
  | 'cover_solar_kw' | 'cover_battery_kw' | 'cover_grid_kw' | 'solar_left_kw'
  | 'solar_kwh' | 'household_kwh' | 'heating_cooling_kwh' | 'mobility_kwh' | 'charge_kwh' | 'discharge_kwh'
  | 'import_kwh' | 'export_kwh'

/** One time step. A column the answer does not name is left out. */
export interface Row {
  t: string
  /** Length of an outlook step (its own coarse steps). */
  hours?: number
  /** Power (kW, + = consumes/charges). */
  kw?: number | null
  /** Energy per day (long view). */
  in_kwh?: number | null
  out_kwh?: number | null
  /** A battery's state of charge (at the end of a planned step). */
  soc_pct?: number | null
  /** The car's state of charge: at a charger, or the car itself. */
  car_soc_pct?: number | null
  /** A threshold device's value (temperature). */
  value?: number | null
  /** What the plan wanted in the past (execution log). */
  intended_kw?: number | null
  /** The solar forecast: of the day before (past), the plan's, the outlook's. */
  pv_forecast_kw?: number | null
  /** A consumer's learned consumption forecast. */
  forecast_kw?: number | null
  /** A slot the on/off cycle corrects: the probability that the current run
   *  or pause still holds, and that the device is on. */
  cycle_hold?: number | null
  cycle_on?: number | null
  /** Import price (per kWh, in the currency). */
  price?: number | null
  price_source?: PriceSource | null
  /** An estimated price of the learned price forecast: the range 8 of 10
   *  real prices landed in (per kWh). */
  price_low?: number | null
  price_high?: number | null
  /** The plan's reason and mode for the step. */
  reason?: string | null
  mode?: string | null
  /** A group: each device's power (kW), or its energy per day (long view). */
  parts?: Record<string, number>
  /** A group, long view: each device's energy given back per day. */
  parts_out?: Record<string, number>
  /** The house: the price of each tariff a load is billed on apart from the house. */
  prices?: Record<string, number>
  /** The house: its values by column (see HouseColumn). */
  [column: string]: unknown
}

export interface Segment {
  kind: SegmentKind
  start: string
  end: string
  /** Step of the rows; null in the outlook (each row has its ``hours``). */
  step_minutes: number | null
  rows: Row[]
}

export interface TimelineData {
  /** null for a group. */
  device_id: string | null
  view: TimelineView
  now: string
  start: string
  end: string
  plan_end: string | null
  outlook_end: string | null
  /** The past is derived (a consumer without a meter), hourly. */
  derived: boolean
  /** The tariff the prices are of: the device's own when it is billed
   *  separately (a heat pump on its own tariff), else the default one;
   *  ``variable``: its price changes with time. */
  tariff: { id: string | null, label: string | null, variable: boolean, estimate?: PriceEstimate | null }
  /** A device kept between two thresholds: the band of its value. */
  band: { unit: string | null, bottom: number | null, top: number | null } | null
  /** The targets of the car's charge plan still ahead (at the charger):
   *  ``source`` "weekly" (the weekly plan), "override" (a day override),
   *  "journey" (a planned journey's target) or "day_type". */
  car_targets: { soc_pct: number, by: string, source: string }[]
  /** The car's charge limit; a target above it is topped off just before it is due. */
  car_charge_limit_pct: number | null
  /** A car that is not plugged in: the session the plan expects (when, with
   *  which charge level, how likely; server ``_expected_sessions``) … */
  expected?: ExpectedSession | null
  /** … or why it has none. */
  not_expected?: NotExpected | null
  /** The house (Home): every car that is not plugged in, with either. */
  expected_cars?: { vehicle_id: string, label: string, expected: ExpectedSession | null, not_expected: NotExpected | null }[]
  /** The latest moment a plan reason ahead points to (its price is what the
   *  reason quotes); null without one. */
  reasons_until?: string | null
  /** A device whose forecast follows its on/off cycle now: its state and
   *  when it likely ends. */
  cycle?: CycleNow | null
  columns: Column[]
  segments: Segment[]
  /** The house, ahead: the shares (0..1) of its consumption without the cars that
   *  solar, the batteries and the grid cover in the next 24 hours (null while it
   *  uses nothing), its energy and the solar it does not need (kWh). */
  cover?: { start: string, end: string, house_kwh: number, solar_left_kwh: number,
    solar: number | null, battery: number | null, grid: number | null }
  /** With a power charge: the same for everything that goes through the meter
   *  (the cars and the charging batteries too). */
  meter?: { start: string, end: string, house_kwh: number, solar_left_kwh: number,
    solar: number | null, battery: number | null, grid: number | null }
  /** The house: the default tariff and each tariff a load is billed on apart from it. */
  tariffs?: { id: string, label: string, default: boolean, variable: boolean, devices: string[] }[]
}

/** The answer for several devices: the group and each device (without price). */
export interface GroupTimeline {
  group: TimelineData
  devices: TimelineData[]
}

export type Trace = PlotTrace

/** A device of a group, with the one colour it has in every lane. */
export interface Part {
  id: string
  label: string
  color: string
}

/** What a series needs to know besides the data. */
export interface SeriesContext {
  category: string | null
  /** Colours of the theme (lib/chartTheme series()). */
  colors: Record<string, string>
  /** The device's own colour in a group (else the colour of its category). */
  color?: string
  /** The Combined lane: the devices it adds up. */
  parts?: Part[]
  /** Bars of the lane stack on each other (up and down from zero). */
  stack?: boolean
}

/** One lane of the chart: a device (or the Combined lane of a group), with
 *  its own power axis and, where it has one, a % or °C axis. */
export interface Lane {
  key: string
  title: string | null
  /** The device's page (the lane's title opens it). */
  to?: string | null
  data: TimelineData
  descriptors: SeriesDescriptor[]
  ctx: SeriesContext
  /** Its height (px), where it is not the standard one. */
  px?: number
}

/** One series of the chart: what it is, where it is drawn and how it is built.
 *  A device category only lists its series; the frame (DeviceTimeline) draws them. */
export interface SeriesDescriptor {
  key: string
  label: string
  axis: Axis
  /** Shown whenever there is data, without a chip to switch it off. */
  always?: boolean
  /** On before the user picks (for chips). */
  defaultOn: (data: TimelineData) => boolean
  /** Whether the data has anything for it (no chip otherwise). */
  available: (data: TimelineData) => boolean
  build: (data: TimelineData, ctx: SeriesContext) => Trace[]
}
