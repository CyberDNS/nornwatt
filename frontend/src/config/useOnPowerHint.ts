// A switch with a power sensor learns its power while on
// (plugins/learned/on_power): its configured value is optional then, and the
// form says what was learned.
import type { ComputedRef } from 'vue'
import type { Specs } from '../api'
import type { LearnedOnPower } from '../lib/learned/types'
import type { DeviceFormModel } from './deviceFormModel'
import { computed, onMounted, ref } from 'vue'
import { fetchLearned } from '../api'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { onPowerText } from '../lib/learned'

/** *params*: the specs of the category's parameters; *stored*: the device is not new. */
export function useOnPowerHint(form: DeviceFormModel, params: ComputedRef<Specs>, stored: boolean) {
  /** The switch has a power sensor bound. */
  const powerBound = computed(() => {
    const b = form.category === 'switch' ? form.capabilities?.power_w : null
    return !!(b && (b.entity || b.import_entity))
  })
  const paramSpecs = computed<Specs>(() => {
    const p = params.value
    if (!powerBound.value || !p.rated_power_w) return p
    return { ...p, rated_power_w: { ...p.rated_power_w, label: t('settings.device.onPower.optional', { label: backendText(p.rated_power_w.label) }) } }
  })
  const onPower = ref<LearnedOnPower | null>(null)
  onMounted(async () => {
    if (!stored || form.category !== 'switch') return
    try {
      onPower.value = (await fetchLearned({ summary: true }))
        .find((i): i is LearnedOnPower => i.kind === 'on_power' && i.switch_id === form.id) ?? null
    } catch { /* the hint says nothing is learned */ }
  })
  const onPowerHint = computed(() => (onPower.value ? onPowerText(onPower.value).hint : null))
  return { powerBound, paramSpecs, onPowerHint }
}
