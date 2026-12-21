// A device as its form holds it (config/store.entry_to_form): what
// DeviceForm and its parts edit and what is saved to config.yaml.
import type { ControlMode } from '../api'

/** A capability's binding: one entity, or one per direction, with its options. */
export type Binding = Record<string, unknown> & { entity?: string, import_entity?: string, export_entity?: string }

/** `history:` per field (power, soc): a binding, or just the entity. */
export type HistorySources = Record<string, Binding | string>

export interface DeviceFormModel {
  id: string
  category: string
  type: string
  label: string
  color: string | null
  import_tariff: string | null
  export_tariff: string | null
  default: boolean
  settings: Record<string, unknown>
  capabilities: Record<string, Binding>
  params: Record<string, unknown>
  metered_by: string | null
  controlled_by: string | null
  included_in: string | null
  forecast: Record<string, unknown> | null
  learning: unknown
  history: HistorySources | null
  ha_discovery: boolean
  control: ControlMode | null
  imported?: boolean
}

export type Connection = 'metered_by' | 'controlled_by' | 'included_in'

export function newDevice(category: string | null): DeviceFormModel {
  return {
    id: '', category: category ?? '', type: '', label: '', color: null,
    import_tariff: null, export_tariff: null, default: false,
    settings: {}, capabilities: {}, params: {},
    metered_by: null, controlled_by: null, included_in: null,
    forecast: null, learning: true, history: null, ha_discovery: true, control: null,
  }
}
