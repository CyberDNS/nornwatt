<script setup lang="ts">
import type { Vehicle } from '../../api'
// Charge a car now, at full power up to a level asked for first (by default
// its charge limit), and stop that again.  It needs the car plugged in at a
// charger that is not disabled; else it says why it cannot.
import { computed, ref } from 'vue'
import { startForceCharge, stopForceCharge } from '../../api'
import { useCarAction } from '../../composables/useCarAction'
import NumberInput from '../NumberInput.vue'
import { t } from '../../i18n'

const props = defineProps<{ ev: Vehicle }>()
const emit = defineEmits<{ refresh: [] }>()
const { busy, errMsg, run } = useCarAction(() => emit('refresh'))

const active = computed(() => props.ev.force_charge != null)
const why = computed(() => (!props.ev.connected
  ? t('cars.chargeNow.plugIn')
  : props.ev.disabled ? t('cars.chargeNow.disabled') : null))
const asking = ref(false)
const soc = ref<number>(90)

function ask() {
  soc.value = props.ev.charge_limit_soc_pct ?? 90
  asking.value = true
}
async function start() {
  if (await run(() => startForceCharge(props.ev.vehicle_id, Number(soc.value)))) asking.value = false
}
const stop = () => run(() => stopForceCharge(props.ev.vehicle_id))
</script>

<template>
  <span class="charge-now" :data-testid="`charge-now-${ev.vehicle_id}`">
    <button
      v-if="active" type="button" class="btn btn-danger" :disabled="busy"
      :title="$t('cars.chargeNow.stopTitle')" data-testid="charge-now-stop" @click="stop"
    >{{ $t('cars.chargeNow.stop') }}</button>
    <span v-else-if="asking" class="ev-force-dialog" data-testid="charge-now-ask">
      <label :for="`charge-now-soc-${ev.vehicle_id}`">{{ $t('cars.chargeNow.chargeTo') }}</label>
      <NumberInput
        :id="`charge-now-soc-${ev.vehicle_id}`" v-model="soc" :decimals="0"
        :disabled="busy" data-testid="charge-now-soc"
      />
      <span>%</span>
      <button type="button" class="btn btn-primary" :disabled="busy" data-testid="charge-now-start" @click="start">{{ $t('cars.chargeNow.start') }}</button>
      <button type="button" class="btn btn-neutral" :disabled="busy" @click="asking = false">{{ $t('cars.chargeNow.cancel') }}</button>
    </span>
    <template v-else>
      <button
        type="button" class="btn btn-primary" :disabled="busy || !!why"
        :title="why ?? $t('cars.chargeNow.title')" data-testid="charge-now-open" @click="ask"
      >{{ $t('cars.chargeNow.open') }}</button>
      <span v-if="why" class="charge-now-why" data-testid="charge-now-why">{{ why }}</span>
    </template>
    <span v-if="errMsg" class="ev-error">{{ errMsg }}</span>
  </span>
</template>

<style scoped>
.charge-now { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.charge-now .ev-force-dialog { padding: 4px 8px; }
.charge-now-why { font-size: .76rem; color: var(--muted-foreground); }
</style>
