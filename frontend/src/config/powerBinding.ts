// A power value read from Home Assistant: which way it counts, in words, and
// one or two entities.  In Nornwatt power is positive when a device draws or
// charges and a meter imports, negative when it gives (config: invert_sign).
import type { Specs } from '../api'
import type { Binding } from './deviceFormModel'
import { t } from '../i18n'

/** Below this (W) a sensor does not tell a direction. */
export const IDLE_W = 10

/** The form of a power or energy binding.  A value with one direction takes
 *  one entity; one the file already reads from two entities stays as it is.
 *  The sign is not a field of its own: the check below the entity sets it. */
export function bindingForm(specs: Specs, twoWay: boolean, value: Binding | undefined): Specs {
  if (!specs.source) return specs
  const out = { ...specs }
  if (out.invert_sign) out.invert_sign = { ...out.invert_sign, hidden: true }
  if (twoWay || value?.import_entity || value?.export_entity) return out
  delete out.source
  delete out.import_entity
  delete out.export_entity
  for (const key of ['entity', 'attribute']) {
    if (out[key]) out[key] = { ...out[key], when: undefined }
  }
  return out
}

/** What a device of *category* does at *watts* (Nornwatt's sign); null: nothing to tell. */
export function directionText(category: string, watts: number): string | null {
  if (Math.abs(watts) < IDLE_W) return null
  const out = watts < 0
  // Solar power is used without its sign: either way it is production.
  if (category === 'pv') return t('settings.check.producing')
  if (category === 'battery') return out ? t('settings.check.discharging') : t('settings.check.charging')
  if (category === 'meter') return out ? t('settings.check.exporting') : t('settings.check.importing')
  return out ? t('settings.check.giving') : t('settings.check.using')
}

/** Whether a sensor with the mean *meanW* must be inverted, for a device with
 *  one direction; null when that cannot be told.  Solar sensors count what is
 *  produced as positive unless their past says otherwise. */
export function invertFor(category: string, twoWay: boolean, meanW: number | null): boolean | null {
  if (twoWay) return null
  const known = meanW != null && Math.abs(meanW) >= 1
  if (category === 'pv') return !known || meanW > 0
  return known ? meanW < 0 : null
}
