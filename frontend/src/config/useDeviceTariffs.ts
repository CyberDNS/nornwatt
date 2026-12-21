// The tariffs of a device in its form (core/tariff_resolution.py): a meter
// names the tariffs of the devices behind it; another device may override
// them ("More settings", with the Home Assistant switch).
import type { Specs } from '../api'
import type { DeviceFormModel } from './deviceFormModel'
import type { Direction } from './useConfig'
import { computed } from 'vue'
import { resolveTariff, useConfig } from './useConfig'

const ADVANCED: Specs = {
  ha_discovery: { kind: 'bool', default: true, advanced: true, label: 'Show in Home Assistant',
    description: 'Publish this device\'s readings to Home Assistant over MQTT' },
}

type Values = Record<string, unknown> | undefined

export function useDeviceTariffs(form: DeviceFormModel) {
  const cfg = useConfig()
  const isMeter = computed(() => form.category === 'meter')
  /** A meter that is behind no other meter is the grid connection. */
  const gridConnection = computed(() => isMeter.value && !form.metered_by)

  // What it would be billed on without its own: its meter's, else the default meter's.
  const inherited = (direction: Direction) => {
    const devices = (cfg.file.value?.devices ?? []).filter(d => d.id !== form.id)
    const self = { id: form.id || '\u0000new', category: form.category, metered_by: form.metered_by,
                   default: form.default }
    return resolveTariff([...devices, self], cfg.tariffEntries.value, self.id, direction)
  }
  const fromLabel = (direction: Direction) => {
    const t = inherited(direction)
    if (!t) return '— none'
    return isMeter.value ? `— from the meter it is behind (${t})` : `— from its meter (${t})`
  }
  const tariffSpecs = computed((): Specs => (isMeter.value
    ? {
        import_tariff: { kind: 'str', tariff: 'import', label: 'Purchase tariff', none_label: fromLabel('import'),
          description: 'What a kWh drawn from the grid costs for the devices behind this meter. '
            + 'Left empty: the tariff of the meter it is behind' },
        export_tariff: { kind: 'str', tariff: 'export', label: 'Feed-in tariff', none_label: fromLabel('export'),
          description: gridConnection.value
            ? 'What every kWh fed into the grid pays'
            : 'The plan and the savings use only the feed-in tariff of the grid connection for now; '
              + 'on a sub-meter it is checked and kept for later' },
        default: { kind: 'bool', label: 'Default meter', default: false,
          description: 'Devices behind no meter (e.g. chargers, loads without "Behind meter") are billed '
            + 'on the tariffs of this meter. Without a default meter: those of the grid connection' },
      }
    : {
        import_tariff: { kind: 'str', tariff: 'import', advanced: true, label: 'Purchase tariff (override)',
          none_label: fromLabel('import'),
          description: 'Only for special cases: bill this device on another purchase tariff than its meter\'s. '
            + 'Usually the meter it is behind sets the tariff (e.g. a difference meter for a heat pump)' },
        export_tariff: { kind: 'str', tariff: 'export', advanced: true, label: 'Feed-in tariff (override)',
          none_label: fromLabel('export'),
          description: 'Only for special cases, as the purchase tariff' },
      }))
  const tariffValues = computed(() => ({
    import_tariff: form.import_tariff ?? undefined,
    export_tariff: form.export_tariff ?? undefined,
    ...(isMeter.value ? { default: form.default || undefined } : {}),
  }))
  function setTariffs(v: Values) {
    form.import_tariff = (v?.import_tariff as string | undefined) ?? null
    form.export_tariff = (v?.export_tariff as string | undefined) ?? null
    form.default = isMeter.value && v?.default === true
  }
  // "More settings" at the end: Home Assistant, and on a device that is no
  // meter its tariff overrides.
  const moreSpecs = computed<Specs>(() => (isMeter.value ? ADVANCED : { ...tariffSpecs.value, ...ADVANCED }))
  const moreValues = computed(() => ({ ...(isMeter.value ? {} : tariffValues.value),
                                       ha_discovery: form.ha_discovery === false ? false : undefined }))
  function setMore(v: Values) {
    if (!isMeter.value) setTariffs(v)
    form.ha_discovery = v?.ha_discovery !== false
  }
  return { isMeter, gridConnection, tariffSpecs, tariffValues, setTariffs, moreSpecs, moreValues, setMore }
}
