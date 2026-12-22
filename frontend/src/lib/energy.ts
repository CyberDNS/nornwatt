// The energy of a device over a period (/api/devices/energy), in the words
// of what the device is: a battery charges and discharges, a meter imports
// and exports, a PV system produces, everything else consumes.
import { t } from '../i18n'
import { fmtKwh, fmtPower } from './format'

export interface DeviceEnergy {
  /** What the device took: consumed, charged, imported (kWh). */
  in_kwh: number
  /** What it gave: produced, discharged, exported (kWh). */
  out_kwh: number
  /** The highest mean power of a 5-minute (or hourly) bucket, W. */
  peak_w: number
}

/** What a device did with energy, in one of its two directions. */
export type EnergyDir = 'produced' | 'charged' | 'discharged' | 'imported' | 'exported' | 'consumed'

/** The two directions of a category (into the device, out of it). */
const DIRECTIONS: Record<string, [EnergyDir | null, EnergyDir | null]> = {
  pv: [null, 'produced'],
  battery: ['charged', 'discharged'],
  meter: ['imported', 'exported'],
  charger: ['charged', null],
  vehicle: ['charged', null],
}

function directions(category: string | null | undefined): [EnergyDir | null, EnergyDir | null] {
  return DIRECTIONS[category ?? ''] ?? ['consumed', null]
}

/** A direction as a label: "Charged". */
export function energyWord(dir: EnergyDir): string {
  return {
    produced: t('home.energy.produced'),
    charged: t('home.energy.charged'),
    discharged: t('home.energy.discharged'),
    imported: t('home.energy.imported'),
    exported: t('home.energy.exported'),
    consumed: t('home.energy.consumed'),
  }[dir]
}

/** A direction with its energy, inside a line: "charged 1.20 kWh". */
function energyAmount(dir: EnergyDir, kwh: number): string {
  const v = fmtKwh(kwh)
  return {
    produced: () => t('home.energy.line.produced', { kwh: v }),
    charged: () => t('home.energy.line.charged', { kwh: v }),
    discharged: () => t('home.energy.line.discharged', { kwh: v }),
    imported: () => t('home.energy.line.imported', { kwh: v }),
    exported: () => t('home.energy.line.exported', { kwh: v }),
    consumed: () => t('home.energy.line.consumed', { kwh: v }),
  }[dir]()
}

const wordsOf = (category: string): [string | null, string | null] => {
  const [into, out] = directions(category)
  return [into && energyWord(into), out && energyWord(out)]
}

/** The words for the two directions (into the device, out of it), read when
 *  used so they follow the language. */
export const ENERGY_WORDS: Record<string, [string | null, string | null]> = {
  get pv() { return wordsOf('pv') },
  get battery() { return wordsOf('battery') },
  get meter() { return wordsOf('meter') },
  get charger() { return wordsOf('charger') },
  get vehicle() { return wordsOf('vehicle') },
}

export function energyWords(category: string | null | undefined): [string | null, string | null] {
  return wordsOf(category ?? '')
}

/** The directions a device has, with their energy. */
export function energyParts(category: string | null | undefined, e: DeviceEnergy): { dir: EnergyDir, label: string, kwh: number }[] {
  const [into, out] = directions(category)
  const parts: { dir: EnergyDir, label: string, kwh: number }[] = []
  if (into) parts.push({ dir: into, label: energyWord(into), kwh: e.in_kwh })
  if (out) parts.push({ dir: out, label: energyWord(out), kwh: e.out_kwh })
  return parts
}

/** One line for a device row: "consumed 1.24 kWh · peak 2.10 kW",
 *  "charged 1.20 kWh · discharged 0.84 kWh". */
export function energyLine(category: string | null | undefined, e: DeviceEnergy | null | undefined): string | null {
  if (!e) return null
  const parts = energyParts(category, e).map(p => energyAmount(p.dir, p.kwh))
  if (!parts.length) return null
  // A peak says something about a load or a producer; a battery or a meter has two directions instead.
  if (parts.length === 1 && e.peak_w >= 1) parts.push(t('home.energy.line.peak', { power: fmtPower(e.peak_w) }))
  return parts.join(' · ')
}
