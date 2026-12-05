// The plan's outlook: the days after the plan in coarse steps, on estimated
// prices (`outlook` of /api/plan, one flow per step with its `hours`).

export interface OutlookFlow {
  timestep: string
  hours: number | null
  pv_kw: number
  grid_import_kw: number
  grid_export_kw: number
  load_kw: number | null
  storage_kw: number
  ev_kw: Record<string, number>
  secondary_kw: number[]
  import_price: number | null
}

export interface OutlookSeries {
  /** Middle of each step and its length in ms: bars as wide as their step. */
  mid: string[]
  widthMs: number[]
  solar: number[]
  fromBatteries: number[]
  fromGrid: number[]
  house: number[]
  cars: number[]
  intoBatteries: number[]
  toGrid: number[]
  /** Import price the outlook planned with (ct/kWh), at each step's start and end. */
  priceX: string[]
  priceCt: (number | null)[]
}

const sum = (values: number[]) => values.reduce((a, v) => a + v, 0)

/** The outlook's flows as chart series (kW per step; sources and uses apart). */
export function outlookSeries(flows: OutlookFlow[]): OutlookSeries {
  const out: OutlookSeries = {
    mid: [], widthMs: [], solar: [], fromBatteries: [], fromGrid: [], house: [], cars: [],
    intoBatteries: [], toGrid: [], priceX: [], priceCt: [],
  }
  for (const f of flows) {
    const ms = (f.hours ?? 1) * 3600_000
    const start = new Date(f.timestep).getTime()
    out.mid.push(new Date(start + ms / 2).toISOString())
    out.widthMs.push(ms)
    out.solar.push(f.pv_kw)
    out.fromBatteries.push(Math.max(0, -f.storage_kw))
    out.intoBatteries.push(Math.max(0, f.storage_kw))
    out.fromGrid.push(f.grid_import_kw)
    out.toGrid.push(f.grid_export_kw)
    out.house.push((f.load_kw ?? 0) + sum(f.secondary_kw ?? []))
    out.cars.push(sum(Object.values(f.ev_kw ?? {})))
    const ct = f.import_price == null ? null : f.import_price * 100
    out.priceX.push(new Date(start).toISOString(), new Date(start + ms).toISOString())
    out.priceCt.push(ct, ct)
  }
  return out
}

/** "Sunday to Wednesday": the days the outlook covers, in local time. */
export function outlookDays(flows: OutlookFlow[], locale?: string): string {
  if (!flows.length) return ''
  const day = (iso: string) => new Date(iso).toLocaleDateString(locale, { weekday: 'long' })
  const last = flows.at(-1)!
  // The last step's start: a step ending at midnight belongs to the day before.
  const first = day(flows[0].timestep)
  const end = day(last.timestep)
  return first === end ? first : `${first} to ${end}`
}
