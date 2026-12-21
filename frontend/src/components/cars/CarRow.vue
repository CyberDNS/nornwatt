<script setup lang="ts">
import type { Charger, Vehicle } from '../../api'
// A car on the Cars page: its row as on Home (the name opens its page) and,
// under it, what can be done with it right away: which charger it uses and
// charging now.  More actions go into the same line (the slot).
import type { DeviceNowRow } from '../../lib/deviceNow'
import ChargeNow from './ChargeNow.vue'
import ChargerSelect from './ChargerSelect.vue'
import DeviceNow from '../devices/DeviceNow.vue'

defineProps<{ ev: Vehicle, row: DeviceNowRow, to: string, chargers: Charger[] }>()
defineEmits<{ refresh: [] }>()
</script>

<template>
  <div class="car-row" :data-testid="`car-row-${ev.vehicle_id}`">
    <DeviceNow :row="row" :to="to" :scale-w="11000" />
    <div class="car-row-actions ev-actions">
      <ChargerSelect
        v-if="chargers.length" :who="ev.vehicle_id" :status="ev.charger_status" :chargers="chargers"
        @refresh="$emit('refresh')"
      />
      <ChargeNow :ev="ev" @refresh="$emit('refresh')" />
      <slot />
    </div>
  </div>
</template>
