<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import CarRow from '../components/cars/CarRow.vue'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import GuestCard from '../components/cars/GuestCard.vue'
import { carLink, useCarRows } from '../composables/useCarRows'
import { useCars } from '../composables/useCars'
import { useControllable } from '../composables/useControllable'
import { carsComingNext, COMING_HOURS } from '../lib/comingNext'
import { injectStatus } from '../composables/useStatus'

// The cars at a glance, like Home: each car as one row as on Home with its
// charger and "charge now", the guest car, and next to them what the cars do
// next; below, their timeline (a lane per car, the price below) and what
// charging at the right time saved.  Targets, the weekly plan and the charging plan are on each car's
// own page.
const status = injectStatus()
const { cars, chargers, controllable, loaded, refresh } = useCars()
const { carRows, guest } = useCarRows(status, cars, chargers, controllable)

const { now } = useControllable()
const coming = computed(() => carsComingNext(controllable.value, now.value))

// Savings are kept per charger, under its default car.
const saved = computed(() => cars.value
  .flatMap((c) => {
    const group = chargers.value.find(ch => ch.default_vehicle === c.vehicle_id)?.charger_id
    return group ? [{ car: c, group }] : []
  }))
const savedMembers = computed(() => saved.value.map(s => ({
  id: s.group, label: s.car.label ?? s.car.vehicle_id, to: carLink(s.car.vehicle_id) + '#saved', anchor: 'saved-' + s.car.vehicle_id,
})))
const timelineDevices = computed(() => cars.value.map(c => ({ device_id: c.vehicle_id, category: 'vehicle', label: c.label })))
</script>

<template>
  <div>
    <div v-if="cars.length" class="group-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-rows" aria-label="Cars" data-testid="cars-rows">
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
