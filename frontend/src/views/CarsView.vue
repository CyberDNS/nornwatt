<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '../composables/usePowerFlow'
import { computed, inject, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import CarRow from '../components/CarRow.vue'
import ComingNextList from '../components/ComingNextList.vue'
import DeviceSavings from '../components/DeviceSavings.vue'
import DeviceTimeline from '../components/DeviceTimeline.vue'
import GuestCard from '../components/GuestCard.vue'
import { carLink, useCarRows } from '../composables/useCarRows'
import { useCars } from '../composables/useCars'
import { carsComingNext, COMING_HOURS } from '../lib/comingNext'

// The cars at a glance, like Home: each car as one row as on Home with its
// charger and "charge now", the guest car, and next to them what the cars do
// next; below, their timeline (a lane per car, the price below) and what
// charging at the right time saved.  Targets, the weekly plan and the charging plan are on each car's
// own page.
/* eslint-disable @typescript-eslint/no-explicit-any */
const status = inject('status') as Ref<Status | null>
const { cars, chargers, controllable, loaded, refresh } = useCars()
const { carRows, guest } = useCarRows(status, cars, chargers, controllable)

const now = ref(new Date())
watch(controllable, () => { now.value = new Date() })
const coming = computed(() => carsComingNext(controllable.value, now.value))

// Savings are kept per charger, under its default car.
const saved = computed(() => cars.value
  .map(c => ({ car: c, group: chargers.value.find((ch: any) => ch.default_vehicle === c.vehicle_id)?.charger_id ?? null }))
  .filter(s => s.group))
const savedMembers = computed(() => saved.value.map(s => ({
  id: s.group, label: s.car.label ?? s.car.vehicle_id, to: carLink(s.car.vehicle_id) + '#saved', anchor: 'saved-' + s.car.vehicle_id,
})))
const timelineDevices = computed(() => cars.value.map(c => ({ device_id: c.vehicle_id, category: 'vehicle', label: c.label })))
</script>

<template>
  <div>
    <div v-if="cars.length" class="cars-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-cars" aria-label="Cars" data-testid="cars-rows">
        <CarRow
          v-for="c in carRows" :key="c.ev.vehicle_id" :ev="c.ev" :row="c.row" :to="c.to" :chargers="chargers"
          @refresh="refresh"
        />
        <GuestCard v-if="guest" :chargers="chargers" :row="guest.row" @refresh="refresh" />
      </section>

      <section class="panel area-next" aria-label="Coming next" data-testid="cars-coming-next">
        <h2>Coming next</h2>
        <ComingNextList :items="coming.items" :more="coming.more" :now="now" :loaded="loaded" whose="each car's">
          No car is planned to change its charging in the next {{ COMING_HOURS }} hours.
        </ComingNextList>
      </section>

      <div class="area-saved">
        <DeviceSavings v-if="saved.length" :members="savedMembers" />
        <p v-else class="section-note">
          Savings are kept per charger, under its default car. No charger has a default car yet.
        </p>
      </div>
    </div>

    <template v-else-if="loaded">
      <div class="panel empty-state">
        <h2>No cars yet</h2>
        <p>Add a vehicle and the charger it uses to plan its charging around prices and PV.</p>
        <RouterLink class="btn btn-primary" to="/settings/devices">Open device settings</RouterLink>
      </div>
      <section v-if="guest" class="panel mt-3" aria-label="Guest car" data-testid="cars-rows">
        <GuestCard :chargers="chargers" :row="guest.row" @refresh="refresh" />
      </section>
    </template>
  </div>
</template>

<style scoped>
/* The glance first: a phone reads the cars, what comes next, the timeline,
   the savings; a desktop puts what comes next on the left of the cars. */
.cars-grid { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "cars" "next" "timeline" "saved"; }
@media (min-width: 1000px) {
  .cars-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr); align-items: start;
    grid-template-areas: "next cars" "timeline timeline" "saved saved"; }
}
.cars-grid > * { min-width: 0; margin-bottom: 0; }
.cars-grid :deep(.device-timeline), .cars-grid :deep(.panel) { margin-bottom: 0; }
.area-timeline { grid-area: timeline; }
.area-cars { grid-area: cars; }
.area-next { grid-area: next; }
.area-saved { grid-area: saved; }
</style>
