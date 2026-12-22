<script setup lang="ts">
import type { Charger, ChargerStatus } from '../../api'
import { ref, computed } from 'vue'
import { readableError, selectEvCharger } from '../../api'
import { markPlanning } from '../../stores/status'
import { t } from '../../i18n'

// Which charger a car (or the guest) charges at.  The last selection wins: a
// car plugged in at that charger is reassigned now, a free charger expects
// this car at its next plug-in.  When another car or a guest has taken this
// car's default charger, the selector shows that charger greyed out until it
// is free again (then the default applies by itself); selecting it again
// takes it back.
const props = withDefaults(defineProps<{
  /** A vehicle id or "guest". */
  who: string
  /** charger_status of /api/vehicles (or built for the guest). */
  status?: ChargerStatus | null
  /** /api/chargers */
  chargers: Charger[]
}>(), { status: null })
const emit = defineEmits<{ refresh: [] }>()

const busy = ref(false)
const errMsg = ref<string | null>(null)
const state = computed(() => props.status?.state ?? 'none')
const value = computed(() => props.status?.charger_id ?? 'none')

const note = computed(() => {
  const s = props.status
  switch (state.value) {
    case 'plugged':  return t('cars.charger.plugged')
    case 'selected': return t('cars.charger.selected')
    case 'default':  return t('cars.charger.default')
    case 'taken':    return s?.plugged
      ? t('cars.charger.takenPlugged', { name: s.by_label })
      : t('cars.charger.takenExpected', { name: s?.by_label })
    default:         return props.who === 'guest' ? t('cars.charger.notHere') : t('cars.charger.noCharger')
  }
})

async function choose(chargerId: string) {
  busy.value = true
  errMsg.value = null
  try {
    await selectEvCharger(props.who, chargerId)
    markPlanning()
    emit('refresh')
  } catch (e) {
    errMsg.value = readableError(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div :class="['ev-charger', 'is-' + state]">
    <select class="ev-charger-select" :value="value" :disabled="busy"
            :aria-label="who === 'guest' ? $t('cars.charger.forGuest') : $t('cars.charger.forCar', { car: who })"
            @change="choose(($event.target as HTMLSelectElement).value)">
      <option v-for="c in chargers" :key="c.charger_id" :value="c.charger_id">⚡ {{ c.label }}</option>
      <option value="none">{{ $t('cars.charger.none') }}</option>
    </select>
    <span class="ev-charger-note">{{ note }}</span>
    <a v-if="state === 'taken'" href="#" class="ev-charger-note" style="color:var(--primary);font-weight:600"
       @click.prevent="choose(value)">{{ $t('cars.charger.takeBack') }}</a>
    <span v-if="errMsg" class="ev-error">{{ errMsg }}</span>
  </div>
</template>
