<script setup lang="ts">
// A battery's value for planning: what the planner holds a stored kWh to be
// worth, shown in ct/kWh with a pencil to set it by hand (cents in the input,
// euros to the server).  *saved*: after a change, so the page can refresh.
import type { LedgerEntry } from '../composables/usePowerFlow'
import { ref } from 'vue'
import { setLedgerBasis } from '../api.js'
import { fmt } from '../lib/format'

const props = defineProps<{ entry: LedgerEntry, label: string }>()
const emit = defineEmits<{ saved: [] }>()

const editing = ref<string | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)

function start() {
  error.value = null
  editing.value = fmt(props.entry.cost_basis_eur_per_kwh * 100, 2)
}
async function save() {
  const value = Number.parseFloat(String(editing.value ?? ''))
  if (Number.isNaN(value) || value < 0) return
  busy.value = true
  try {
    await setLedgerBasis(props.entry.device_id, value / 100)
    editing.value = null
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
    <span v-if="editing !== null" class="basis-edit">
      <input
        v-model="editing" type="number" inputmode="decimal" step="0.1" min="0"
        :aria-label="'Value for planning of ' + label"
      >
      <span class="link-row-sub">ct/kWh</span>
      <button class="btn btn-primary" :disabled="busy" @click="save">Save</button>
      <button class="btn btn-neutral" aria-label="Cancel" @click="editing = null">×</button>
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
