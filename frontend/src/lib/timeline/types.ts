// The timeline of one device (/api/devices/{id}/timeline): what was measured,
// what the plan does next and what its outlook expects, in segments whose
// rows carry every value on the segment's own time steps.

export type TimelineView = 'short' | 'mid' | 'long'

/** A part of time in the data. */
export type SegmentKind = 'past' | 'plan' | 'outlook'

/** How a series looks: by the part of time it shows. */
export type Look = 'measured' | 'intended' | 'plan' | 'outlook'

/** Where a price comes from: paid, published day-ahead, or estimated. */
export type PriceSource = 'actual' | 'day_ahead' | 'estimated'

/** The vertical axis a series is drawn on. */
export type Axis = 'kw' | 'pct' | 'value' | 'price'

/** The values a row can carry (``columns`` names those that have data). */
export type Column = 'kw' | 'in_kwh' | 'out_kwh' | 'soc_pct' | 'car_soc_pct' | 'value' | 'intended_kw'
  | 'pv_forecast_kw' | 'forecast_kw' | 'price'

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
  /** Import price (€/kWh). */
  price?: number | null
  price_source?: PriceSource | null
  /** The plan's reason and mode for the step. */
  reason?: string | null
  mode?: string | null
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
  device_id: string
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
  tariff: { id: string | null, label: string | null, variable: boolean }
  /** A device kept between two thresholds: the band of its value. */
  band: { unit: string | null, bottom: number | null, top: number | null } | null
  /** The next charge target of the car (at the charger). */
  car_target: { soc_pct: number, by: string } | null
  columns: Column[]
  segments: Segment[]
}

/* eslint-disable @typescript-eslint/no-explicit-any */
export type Trace = Record<string, any>

/** What a series needs to know besides the data. */
export interface SeriesContext {
  category: string | null
  /** Colours of the theme (lib/chartTheme series()). */
  colors: Record<string, string>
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
