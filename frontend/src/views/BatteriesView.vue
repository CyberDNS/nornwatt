<script setup lang="ts">
import { RouterLink } from 'vue-router'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import { useDeviceGroup } from '../composables/useDeviceGroup'
import { batteriesComingNext, COMING_HOURS } from '../lib/comingNext'
import { batteryNow } from '../lib/deviceNow'

// The batteries at a glance, like the Cars page: each battery as one row as
// on Home, and next to them what the batteries do next; below, their timeline
// (together and a lane each, the price below) and what they saved.  What is
// stored and what it cost is on each battery's own page.
const {
  live: batteries, rows, scale, coming, timelineDevices, now, planLoaded, statusLoaded: loaded,
} = useDeviceGroup({
  filter: d => d.category === 'battery',
  nowRow: batteryNow,
  comingNext: (entries, _ids, now) => batteriesComingNext(entries, now),
})
</script>

<template>
  <div>
    <div v-if="batteries.length" class="group-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-rows" aria-label="Batteries" data-testid="batteries-rows">
        <DeviceNow v-for="b in rows" :key="b.row.id" :row="b.row" :to="b.to" :scale-w="scale" />
      </section>

      <section class="panel area-next" aria-label="Coming next" data-testid="batteries-coming-next">
        <h2>Coming next</h2>
        <ComingNextList :items="coming.items" :more="coming.more" :now="now" :loaded="planLoaded" whose="each battery's">
          No battery is planned to change in the next {{ COMING_HOURS }} hours.
        </ComingNextList>
      </section>

      <div class="area-saved">
        <DeviceSavings group="batteries" />
      </div>
    </div>

    <div v-else-if="loaded" class="panel empty-state">
      <h2>No batteries yet</h2>
      <p>Add a home battery to charge it when power is cheap or the sun shines, and use it when power is dear.</p>
      <RouterLink class="btn btn-primary" to="/settings/devices">Open device settings</RouterLink>
    </div>
  </div>
</template>
