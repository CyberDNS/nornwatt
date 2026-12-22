<script setup lang="ts">
// A battery's value for planning: what the planner holds a stored kWh to be
// worth, shown in ct/kWh with a pencil to set it by hand (cents in the input,
// euros to the server).  *saved*: after a change, so the page can refresh.
import type { LedgerEntry } from '../../api'
import { ref } from 'vue'
import { setLedgerBasis } from '../../api'
import { fmt } from '../../lib/format'
import NumberInput from '../NumberInput.vue'

const props = defineProps<{ entry: LedgerEntry, label: string }>()
const emit = defineEmits<{ saved: [] }>()

const editing = ref(false)
const value = ref<number | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)

function start() {
  error.value = null
  value.value = Math.round(props.entry.cost_basis_eur_per_kwh * 10_000) / 100
  editing.value = true
}
async function save() {
  const ct = value.value
  if (ct == null || ct < 0) return
  busy.value = true
  try {
    await setLedgerBasis(props.entry.device_id, ct / 100)
    editing.value = false
    emit('saved')
  } catch (e) {
    error.value = `Could not save the cost basis: ${(e as Error).message}`
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <span class="ledger-basis" data-testid="ledger-basis">
    <span v-if="editing" class="basis-edit">
      <NumberInput
        v-model="value" :decimals="2" :min-decimals="2"
        :aria-label="'Value for planning of ' + label"
      />
      <span class="link-row-sub">ct/kWh</span>
      <button class="btn btn-primary" :disabled="busy" @click="save">Save</button>
      <button class="btn btn-neutral" aria-label="Cancel" @click="editing = false">×</button>
    </span>
    <template v-else>
      <span class="basis-value">{{ fmt(entry.cost_basis_eur_per_kwh * 100, 1) }} ct/kWh</span>
      <button
        class="btn btn-neutral btn-edit" title="Edit the value for planning"
        :aria-label="'Edit the value for planning of ' + label" @click="start"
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
