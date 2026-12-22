// The unit of a numeric setting (ParamSpec.unit, and its unit_key: a thermal
// device's thresholds are in the device's own unit).  The config UI shows and
// takes such a value in the installation's units (lib/format); config.yaml
// keeps the unit the spec names.
import type { ParamSpec } from '../../api'
import type { FormScope } from './scope'
import type { Quantity } from '../../lib/format'
import { fmtUpTo, quantityOfUnit, shownUnit, toShownIn } from '../../lib/format'

/** The unit *spec*'s value is written in, given the form around it. */
export function specUnit(spec: ParamSpec, scope: FormScope | null): string {
  const unit = spec.unit ?? ''
  if (!spec.unit_key || !unit.includes('°C')) return unit
  const own = scope?.lookup(spec.unit_key, v => typeof v === 'string' && v !== '')
  return typeof own === 'string' ? unit.replace('°C', own) : unit
}

/** What the value of a setting in *unit* is converted as (null: not at all). */
export function specQuantity(unit: string): Quantity | null {
  return quantityOfUnit(unit)
}

/** The label with the unit it names shown in the installation's:
 *  "Consumption for journeys (kWh/100 km)" → "… (kWh/100 mi)". */
export function shownLabel(label: string, unit: string): string {
  if (!unit || !specQuantity(unit)) return label
  return label.replace(`(${unit})`, `(${shownUnit(unit)})`)
}

/** A limit of a setting in *unit*, as shown: "1.61". */
export function shownLimit(v: number, unit: string): string {
  return fmtUpTo(specQuantity(unit) ? toShownIn(unit, v) : v, 2)
}
