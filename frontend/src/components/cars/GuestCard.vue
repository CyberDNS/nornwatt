<script setup lang="ts">
import type { Charger, ChargerStatus } from '../../api'
import type { DeviceNowRow } from '../../lib/deviceNow'
import { ref, computed } from 'vue'
import { readableError, setGuestMode } from '../../api'
import { markPlanning } from '../../stores/status'
import ChargerSelect from './ChargerSelect.vue'
import DeviceNow from '../devices/DeviceNow.vue'
import { guestNow } from '../../lib/deviceNow'
import { t } from '../../i18n'

// A visitor's car, as a row like each car's (where it is, its power while it
// charges) with, under it, which charger it uses (until it is unplugged) and how it
// charges there: PV surplus only, or full power now.  When the guest leaves,
// the charger's default car and its configured guest mode apply again.
const modes = () => [
  { id: 'pv_only', label: t('cars.guest.pv'), title: t('cars.guest.pvTitle') },
  { id: 'instant', label: t('cars.chargeNow.open'), title: t('cars.chargeNow.title') },
]

const props = withDefaults(defineProps<{
  /** /api/chargers */
  chargers: Charger[]
  /** Its DeviceNow row (default: from the chargers). */
  row?: DeviceNowRow | null
}>(), { row: null })
const emit = defineEmits<{ refresh: [] }>()

const busy = ref(false)
const errMsg = ref<string | null>(null)

// The charger the guest is plugged in at, else the one it is expected at.
const charger = computed(() =>
  props.chargers.find(c => c.session?.guest)
  ?? props.chargers.find(c => !c.session && c.next_vehicle === 'guest') ?? null)
const status = computed<ChargerStatus>(() => (!charger.value
  ? { charger_id: null, state: 'none' }
  : { charger_id: charger.value.charger_id, state: charger.value.session ? 'plugged' : 'selected' }))
const mode = computed(() => charger.value?.guest_mode ?? 'pv_only')
const nowRow = computed(() => props.row ?? guestNow(props.chargers))

async function choose(m: string) {
  if (m === mode.value || !charger.value) return
  busy.value = true
  errMsg.value = null
  try {
    await setGuestMode(m)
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
  <div class="car-row guest-row" data-testid="guest-row">
    <DeviceNow :row="nowRow" :scale-w="11000" />
    <div class="car-row-actions ev-actions">
      <ChargerSelect who="guest" :status="status" :chargers="chargers" @refresh="$emit('refresh')" />
      <div class="guest-modes" role="group" :aria-label="$t('cars.guest.modesLabel')">
        <button v-for="m in modes()" :key="m.id" type="button" :title="m.title"
                :class="['guest-mode', { 'is-on': mode === m.id }]" :aria-pressed="mode === m.id"
                :disabled="busy || !charger" @click="choose(m.id)">{{ m.label }}</button>
      </div>
      <span v-if="errMsg" class="ev-error">{{ errMsg }}</span>
    </div>
  </div>
</template>
