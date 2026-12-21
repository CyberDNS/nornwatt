// Presets (core/presets.py): a ready-made device for a common integration.
// Picking one asks for its variables (an entity prefix, …) and fills the
// form; nothing is saved until the user saves the form.
import type { DeviceFormModel } from './deviceFormModel'
import { computed, reactive, watch } from 'vue'
import { clone, useConfig } from './useConfig'

/** *value* with every {variable} replaced by what the user entered (unknown ones stay). */
export function fillVariables<T>(value: T, values: Record<string, string>): T {
  const fill = (v: unknown): unknown => {
    if (typeof v === 'string') return v.replace(/\{([a-z_][a-z0-9_]*)\}/g, (m, name: string) => values[name] ?? m)
    if (Array.isArray(v)) return v.map(fill)
    if (v && typeof v === 'object') {
      return Object.fromEntries(Object.entries(v).map(([k, x]) => [fill(k), fill(x)]))
    }
    return v
  }
  return fill(value) as T
}

export function useDevicePreset(form: DeviceFormModel) {
  const { schema } = useConfig()
  const presets = computed(() => (schema.value?.presets ?? []).filter(p => p.category === form.category))
  const preset = reactive<{ id: string, values: Record<string, string> }>({ id: '', values: {} })
  const chosenPreset = computed(() => presets.value.find(p => p.id === preset.id) ?? null)
  watch(() => preset.id, () => {
    preset.values = Object.fromEntries(Object.entries(chosenPreset.value?.variables ?? {})
      .map(([name, v]) => [name, v.example ?? '']))
  })
  function applyPreset() {
    const p = chosenPreset.value
    if (!p) return
    const device = fillVariables(p.device, preset.values) as Partial<DeviceFormModel>
    form.type = device.type ?? ''
    form.settings = clone(device.settings ?? {})
    form.capabilities = clone(device.capabilities ?? {})
    form.params = { ...form.params, ...clone(device.params ?? {}) }
    if (!form.label) form.label = p.title.replace(/ \(.*\)$/, '')
  }
  return { presets, preset, chosenPreset, applyPreset }
}
