// What a setting takes while it is left empty, as the config UI shows it.
// Most settings have a fixed default ("default: 5"); a regional setting
// (time zone, currency, …) inherits Home Assistant's value, which the config
// API puts into the spec: `default`, `default_source` ('homeassistant' |
// 'fallback') and `default_note` ("Europe/Zurich, from Home Assistant").
import type { ParamSpec } from '../../api'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'

const isEmpty = (v: unknown) => v == null || v === ''

/** The line that says what an empty setting takes, or '' (set, or nothing to say). */
export function inheritedNote(spec: ParamSpec, value: unknown): string {
  if (!isEmpty(value)) return ''
  if (typeof spec.default_note === 'string' && spec.default_note) return backendText(spec.default_note)
  return spec.default != null ? t('settings.field.defaultValue', { value: String(spec.default) }) : ''
}

/** The placeholder of an empty text-like field: what applies while it is empty. */
export function inheritedPlaceholder(spec: ParamSpec): string {
  return inheritedNote(spec, undefined)
}

/** The mark of the default option of a dropdown: "(default)" or "(from Home Assistant)". */
export function defaultMark(spec: ParamSpec): string {
  return ' ' + (spec.default_source === 'homeassistant' ? t('settings.field.fromHa') : t('settings.field.default'))
}
