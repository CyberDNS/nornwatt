// The timeline of one device (/api/devices/{id}/timeline): what was measured,
// what the plan does next and what its outlook expects, on one time axis.

export type TimelineView = 'short' | 'mid' | 'long'

/** Which part of time a series shows; each has its own look. */
export type Segment = 'measured' | 'intended' | 'plan' | 'outlook'

/** The vertical axis a series is drawn on. */
export type Axis = 'kw' | 'pct' | 'value' | 'price'

export interface MeasuredPoint { t: string, kw: number | null, soc_pct: number | null }
export interface DayEnergy { t: string, in_kwh: number, out_kwh: number }
export interface PlanPoint {
  t: string
  kw: number
  soc_pct: number | null
  value: number | null
  reason: string | null
  mode: string | null
}
export interface OutlookPoint { t: string, hours: number, kw: number, soc_pct: number | null }
export interface KwPoint { t: string, kw: number | null }
export interface PricePoint { t: string, price: number | null, estimated?: boolean }
export interface OutlookPrice { t: string, hours: number, price: number }
export interface ValuePoint { t: string, v: number }

export interface TimelineData {
  device_id: string
  view: TimelineView
  now: string
  start: string
  end: string
  /** Step of the measured rows (5, 60 or 1440 minutes). */
  step_minutes: number
  plan_step_minutes: number | null
  /** The measured rows are derived (a consumer without a meter), hourly. */
  derived: boolean
  /** Per 5 minutes or per hour (short, mid); per local day in kWh (long). */
  measured: (MeasuredPoint | DayEnergy)[]
  plan: PlanPoint[]
  outlook: OutlookPoint[]
  /** What the plan wanted in the past (execution log). */
  intended: KwPoint[]
  price: {
    /** The tariff the prices are of: the device's own when it is billed
     *  separately (a heat pump on its own tariff), else the default one. */
    tariff_id: string | null
    tariff_label: string | null
    /** The import price changes with time (a variable tariff). */
    variable: boolean
    measured: PricePoint[]
    day_ahead: PricePoint[]
    outlook: OutlookPrice[]
  }
  /** A device kept between two thresholds: its value (temperature) and band. */
  value: {
    unit: string | null
    bottom: number | null
    top: number | null
    measured: ValuePoint[]
    planned: ValuePoint[]
  } | null
  /** The solar forecast (a PV system's timeline, with a single PV system). */
  pv_forecast: { past: KwPoint[], plan: KwPoint[], outlook: { t: string, hours: number, kw: number }[] } | null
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
