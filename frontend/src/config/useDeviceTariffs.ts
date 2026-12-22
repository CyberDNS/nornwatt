// The tariffs of a device in its form (core/tariff_resolution.py): a meter
// names the tariffs of the devices behind it; another device may override
// them ("More settings", with the Home Assistant switch).
import type { Specs } from '../api'
import type { DeviceFormModel } from './deviceFormModel'
import type { Direction } from './useConfig'
import { computed } from 'vue'
import { t } from '../i18n'
import { resolveTariff, useConfig } from './useConfig'

const advanced = (): Specs => ({
  ha_discovery: { kind: 'bool', default: true, advanced: true, label: t('settings.tariffs.device.haDiscovery'),
    description: t('settings.tariffs.device.haDiscoveryHint') },
})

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
    const tariff = inherited(direction)
    if (!tariff) return t('settings.none')
    return isMeter.value ? t('settings.tariffs.device.fromMeterBehind', { tariff }) : t('settings.tariffs.device.fromMeter', { tariff })
  }
  const tariffSpecs = computed((): Specs => (isMeter.value
    ? {
        import_tariff: { kind: 'str', tariff: 'import', label: t('settings.tariffs.device.purchase'), none_label: fromLabel('import'),
          description: t('settings.tariffs.device.purchaseHint') },
        export_tariff: { kind: 'str', tariff: 'export', label: t('settings.tariffs.device.feedIn'), none_label: fromLabel('export'),
          description: gridConnection.value
            ? t('settings.tariffs.device.feedInGridHint')
            : t('settings.tariffs.device.feedInSubHint') },
        default: { kind: 'bool', label: t('settings.tariffs.device.defaultMeter'), default: false,
          description: t('settings.tariffs.device.defaultMeterHint') },
      }
    : {
        import_tariff: { kind: 'str', tariff: 'import', advanced: true, label: t('settings.tariffs.device.purchaseOverride'),
          none_label: fromLabel('import'),
          description: t('settings.tariffs.device.purchaseOverrideHint') },
        export_tariff: { kind: 'str', tariff: 'export', advanced: true, label: t('settings.tariffs.device.feedInOverride'),
          none_label: fromLabel('export'),
          description: t('settings.tariffs.device.feedInOverrideHint') },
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
  const moreSpecs = computed<Specs>(() => (isMeter.value ? advanced() : { ...tariffSpecs.value, ...advanced() }))
  const moreValues = computed(() => ({ ...(isMeter.value ? {} : tariffValues.value),
                                       ha_discovery: form.ha_discovery === false ? false : undefined }))
  function setMore(v: Values) {
    if (!isMeter.value) setTariffs(v)
    form.ha_discovery = v?.ha_discovery !== false
  }
  return { isMeter, gridConnection, tariffSpecs, tariffValues, setTariffs, moreSpecs, moreValues, setMore }
}
