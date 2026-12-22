<script setup lang="ts">
// A battery's value for planning: what the planner holds a stored kWh to be
// worth, shown per kWh in the price unit (ct/kWh) with a pencil to set it by
// hand (that unit in the input, the currency's major unit to the server).  *saved*: after a change, so the page can refresh.
import type { LedgerEntry } from '../../api'
import { computed, ref } from 'vue'
import { setLedgerBasis } from '../../api'
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
import { fmtPricePerKwh, priceScale } from '../../lib/money'
=======
import { fmt } from '../../lib/format'
import { t } from '../../i18n'
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
import NumberInput from '../NumberInput.vue'

const props = defineProps<{ entry: LedgerEntry, label: string }>()
const emit = defineEmits<{ saved: [] }>()

const editing = ref(false)
const value = ref<number | null>(null)
const scale = computed(() => priceScale())
const busy = ref(false)
const error = ref<string | null>(null)

function start() {
  error.value = null
  const { factor, decimals } = scale.value
  value.value = Math.round(props.entry.cost_basis_per_kwh * factor * 10 ** decimals) / 10 ** decimals
  editing.value = true
}
async function save() {
  const shown = value.value
  if (shown == null || shown < 0) return
  busy.value = true
  try {
    await setLedgerBasis(props.entry.device_id, shown / scale.value.factor)
    editing.value = false
    emit('saved')
  } catch (e) {
    error.value = t('devices.ledger.saveFailed', { error: (e as Error).message })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <span class="ledger-basis" data-testid="ledger-basis">
    <span v-if="editing" class="basis-edit">
      <NumberInput
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
        v-model="value" :decimals="scale.decimals" :min-decimals="scale.decimals"
        :aria-label="'Value for planning of ' + label"
      />
      <span class="link-row-sub">{{ scale.perKwh }}</span>
      <button class="btn btn-primary" :disabled="busy" @click="save">Save</button>
      <button class="btn btn-neutral" aria-label="Cancel" @click="editing = false">×</button>
    </span>
    <template v-else>
      <span class="basis-value">{{ fmtPricePerKwh(entry.cost_basis_per_kwh) }}</span>
=======
        v-model="value" :decimals="2" :min-decimals="2"
        :aria-label="$t('devices.ledger.valueOf', { name: label })"
      />
      <span class="link-row-sub">{{ $t('devices.unit.ctPerKwh') }}</span>
      <button class="btn btn-primary" :disabled="busy" @click="save">{{ $t('devices.actions.save') }}</button>
      <button class="btn btn-neutral" :aria-label="$t('devices.actions.cancel')" @click="editing = false">×</button>
    </span>
    <template v-else>
      <span class="basis-value">{{ $t('devices.unit.ct', { ct: fmt(entry.cost_basis_eur_per_kwh * 100, 1) }) }}</span>
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
      <button
        class="btn btn-neutral btn-edit" :title="$t('devices.ledger.edit')"
        :aria-label="$t('devices.ledger.editOf', { name: label })" @click="start"
      >
        ✎
      </button>
    </template>
    <span v-if="error" class="ev-error block" role="alert">{{ error }}</span>
  </span>
</template>

<style scoped>
.ledger-basis .basis-edit { justify-content: flex-start; flex-wrap: wrap; }
</style>
