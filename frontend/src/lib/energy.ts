// The energy of a device over a period (/api/devices/energy), in the words
// of what the device is: a battery charges and discharges, a meter imports
// and exports, a PV system produces, everything else consumes.
import { fmtKwh, fmtPower } from './format'

export interface DeviceEnergy {
  /** What the device took: consumed, charged, imported (kWh). */
  in_kwh: number
  /** What it gave: produced, discharged, exported (kWh). */
  out_kwh: number
  /** The highest mean power of a 5-minute (or hourly) bucket, W. */
  peak_w: number
}

/** The words for the two directions (into the device, out of it). */
export const ENERGY_WORDS: Record<string, [string | null, string | null]> = {
  pv: [null, 'Produced'],
  battery: ['Charged', 'Discharged'],
  meter: ['Imported', 'Exported'],
  charger: ['Charged', null],
  vehicle: ['Charged', null],
}

export function energyWords(category: string | null | undefined): [string | null, string | null] {
  return ENERGY_WORDS[category ?? ''] ?? ['Consumed', null]
}

/** The directions a device has, with their energy. */
export function energyParts(category: string | null | undefined, e: DeviceEnergy): { label: string, kwh: number }[] {
  const [into, out] = energyWords(category)
  const parts: { label: string, kwh: number }[] = []
  if (into) parts.push({ label: into, kwh: e.in_kwh })
  if (out) parts.push({ label: out, kwh: e.out_kwh })
  return parts
}

/** One line for a device row: "consumed 1.24 kWh · peak 2.10 kW",
 *  "charged 1.20 kWh · discharged 0.84 kWh". */
export function energyLine(category: string | null | undefined, e: DeviceEnergy | null | undefined): string | null {
  if (!e) return null
  const parts = energyParts(category, e).map(p => `${p.label.toLowerCase()} ${fmtKwh(p.kwh)}`)
  if (!parts.length) return null
  // A peak says something about a load or a producer; a battery or a meter has two directions instead.
  if (parts.length === 1 && e.peak_w >= 1) parts.push(`peak ${fmtPower(e.peak_w)}`)
  return parts.join(' · ')
}
