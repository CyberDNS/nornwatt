// What devices are for (core/device_model.py: Purpose): how the UI groups
// them.  The category says how Nornwatt treats a device; the purpose says
// where a user looks for it — a heat pump that is only measured is a consumer
// by category and heating by purpose.
import type { Component } from 'vue'
import { BatteryMedium, Car, EvCharger, Gauge, Heater, Plug, Sun, Thermometer, ToggleRight } from '@lucide/vue'
import { t } from '../i18n'

export const PURPOSE_ORDER = ['generation', 'storage', 'mobility', 'heating_cooling', 'appliance', 'metering']

// The titles are getters: they are read from the catalogue when used, so
// they follow the language.
export const PURPOSE_TITLES: Record<string, string> = {
  get generation() { return t('devices.purpose.generation') },
  get storage() { return t('devices.purpose.storage') },
  get mobility() { return t('devices.purpose.mobility') },
  get heating_cooling() { return t('devices.purpose.heatingCooling') },
  get appliance() { return t('devices.purpose.appliance') },
  get metering() { return t('devices.purpose.metering') },
}

export const PURPOSE_ICONS: Record<string, Component> = {
  generation: Sun,
  storage: BatteryMedium,
  mobility: Car,
  heating_cooling: Heater,
  appliance: Plug,
  metering: Gauge,
}

/** The icon of each category (the choice of a new device). */
export const KIND_ICONS: Record<string, Component> = {
  meter: Gauge, pv: Sun, battery: BatteryMedium, vehicle: Car, charger: EvCharger, thermal_load: Heater,
  switch: ToggleRight, consumer: Plug, sensor: Thermometer,
}

/** For a backend without purposes: the purpose a category stands for. */
const CATEGORY_PURPOSE: Record<string, string> = {
  pv: 'generation', battery: 'storage', vehicle: 'mobility', charger: 'mobility',
  thermal_load: 'heating_cooling', switch: 'appliance', consumer: 'appliance',
  meter: 'metering', sensor: 'metering',
}

export function purposeOf(device: { purpose?: string | null, category?: string | null }): string {
  return device.purpose ?? CATEGORY_PURPOSE[device.category ?? ''] ?? 'appliance'
}

/** What a device is, in the words of its page ("Kind"). */
export const KIND_TITLES: Record<string, string> = {
  get pv() { return t('devices.kind.pv') },
  get battery() { return t('devices.kind.battery') },
  get vehicle() { return t('devices.kind.vehicle') },
  get charger() { return t('devices.kind.charger') },
  get thermal_load() { return t('devices.kind.thermalLoad') },
  get switch() { return t('devices.kind.switch') },
  get consumer() { return t('devices.kind.consumer') },
  get meter() { return t('devices.kind.meter') },
  get sensor() { return t('devices.kind.sensor') },
}

/** How far Nornwatt is involved with a device. */
export type ControlLevel = 'controlled' | 'observed' | 'measured'

export const CONTROL_TITLES: Record<ControlLevel, string> = {
  get controlled() { return t('devices.control.controlled') },
  get observed() { return t('devices.control.observed') },
  get measured() { return t('devices.control.measured') },
}

export function controlLevel(device: { control?: string | null }): ControlLevel {
  if (device.control === 'active') return 'controlled'
  if (device.control === 'observe') return 'observed'
  return 'measured'
}
