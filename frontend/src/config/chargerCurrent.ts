// A charger's highest power is entered once, in kW; the current that goes
// with it (what the wallbox is told) follows from the phases and the voltage.
const DEFAULT_KW = 11
const DEFAULT_A = 16

/** The current (A) of *kw* on *phases* at *voltage*, rounded to whole amperes. */
export function currentOf(kw: number, phases: number, voltage: number): number {
  return Math.round(kw * 1000 / (phases * voltage))
}

/** The max_current_a to write for the entered power; undefined: the default fits. */
export function maxCurrent(params: Record<string, unknown>, settings: Record<string, unknown>): number | undefined {
  const num = (v: unknown, d: number) => (typeof v === 'number' && v > 0 ? v : d)
  const a = currentOf(num(params.max_power_kw, DEFAULT_KW), num(settings.phases, 3), num(settings.voltage_v, 230))
  return a === DEFAULT_A ? undefined : a
}
