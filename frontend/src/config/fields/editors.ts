// Which editor a spec gets.  Everything that edits a config value goes
// through here, so a new kind of value needs one new editor component and one
// line in this function.
import type { ParamSpec } from '../../api'
import { hasNestedFields } from './items'

export type Editor = 'secret' | 'profile' | 'learning' | 'weekdays' | 'workdays' | 'time' | 'month_day' | 'tou_periods'
  | 'notify_target' | 'swatch' | 'holiday_place' | 'search' | 'plugin' | 'device' | 'tariff' | 'json' | 'cards' | 'table' | 'list'
  | 'trade_margin' | 'object' | 'map' | 'entity' | 'entity-value' | 'scalar'

export function editorFor(spec: ParamSpec, value: unknown): Editor {
  const isObj = value != null && typeof value === 'object'
  if (spec.secret || (isObj && ('!secret' in value || '!hidden' in value))) return 'secret'
  if (spec.widget === 'load_profile') return 'profile'
  if (spec.widget?.startsWith('learning')) return 'learning'
  if (spec.widget === 'weekdays') return 'weekdays'
  if (spec.widget === 'workdays') return 'workdays'
  if (spec.widget === 'time' || spec.widget === 'time_end') return 'time'
  if (spec.widget === 'month_day') return 'month_day'
  if (spec.widget === 'tou_periods') return 'tou_periods'
  if (spec.widget === 'notify_target') return 'notify_target'
  if (spec.widget === 'swatch') return 'swatch'
  if (spec.widget === 'trade_margin') return 'trade_margin'
  if (spec.widget === 'holiday_place') return 'holiday_place'
  if (spec.widget === 'search' && spec.choices) return 'search'
  if (spec.plugin) return 'plugin'
  if (spec.ref) return 'device'
  if (spec.tariff) return 'tariff'
  if (spec.kind === 'list') {
    if (!spec.items) return 'json'
    if (spec.items.fields) return hasNestedFields(spec.items.fields) ? 'cards' : 'table'
    return 'list'
  }
  if (spec.kind === 'dict') {
    if (spec.fields) return 'object'
    if (spec.values) return 'map'
    return 'json'
  }
  if (spec.entity) return 'entity'
  if (spec.options_from || spec.attribute_of) return 'entity-value'
  return 'scalar'
}

/** Editors that need the full width of a form. */
export const WIDE: ReadonlySet<Editor> = new Set<Editor>(
  ['holiday_place', 'table', 'cards', 'tou_periods', 'list', 'map', 'object', 'json', 'profile', 'plugin', 'learning', 'trade_margin'])
