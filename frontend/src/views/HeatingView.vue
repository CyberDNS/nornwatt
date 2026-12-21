<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import { useDeviceGroup } from '../composables/useDeviceGroup'
import { COMING_HOURS, devicesComingNext } from '../lib/comingNext'
import { heatingNow } from '../lib/deviceNow'
import { purposeOf } from '../lib/purposes'

// Heating and cooling at a glance, laid out like the Cars page: each device
// as one row as on Home, next to them what the plan changes next; below, the
// timeline (a lane per device, the price below) and what running them at the
// right time saved.  Whether Nornwatt runs a device or only measures it, it
// is one row; a plug and the load behind it are one device.  What was learned
// and the plan of a device are on its own page.
const {
  live, planned: run, rows, scale, coming, timelineDevices, savedMembers, now, planLoaded: loaded, statusLoaded,
} = useDeviceGroup({
  filter: d => purposeOf(d) === 'heating_cooling',
  nowRow: heatingNow,
  comingNext: (entries, ids, now) => devicesComingNext(entries, ids.all, now),
})
const empty = computed(() => loaded.value && statusLoaded.value && !live.value.length)
</script>

<template>
  <div>
    <div v-if="live.length" class="heating-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-devices" aria-label="Heating and cooling" data-testid="heating-rows">
        <DeviceNow v-for="h in rows" :key="h.row.id" :row="h.row" :to="h.to" :scale-w="scale" />
      </section>

      <section class="panel area-next" aria-label="Coming next" data-testid="heating-coming-next">
        <h2>Coming next</h2>
        <p v-if="!run.length" class="section-note" data-testid="purpose-plan-none">
          Nornwatt plans none of these devices. What they are expected to consume is in the timeline
          as their plan ("Expected (not controlled)").
        </p>
        <ComingNextList v-else :items="coming.items" :more="coming.more" :now="now" :loaded="loaded" whose="each device's">
          No heating or cooling device is planned to change in the next {{ COMING_HOURS }} hours.
        </ComingNextList>
      </section>

      <div class="area-saved">
        <DeviceSavings v-if="run.length" :members="savedMembers" />
        <p v-else class="section-note" data-testid="purpose-savings-none">
          <b>What they saved:</b> Nornwatt only measures these devices. It decides nothing here, so there is nothing it
          could have saved.
        </p>
      </div>
    </div>

    <div v-if="empty" class="panel empty-state">
      <h2>No heating or cooling yet</h2>
      <p>Add a heater, a boiler or an air conditioner, or mark a consumer (a heat pump that is only measured) as heating or cooling in its settings.</p>
      <RouterLink class="btn btn-primary" to="/settings/devices">Open device settings</RouterLink>
    </div>
  </div>
</template>

<style scoped>
/* The glance first: a phone reads the devices, what comes next, the
   timeline, the savings; a desktop puts what comes next on the left. */
.heating-grid { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "devices" "next" "timeline" "saved"; }
@media (min-width: 1000px) {
  .heating-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr); align-items: start;
    grid-template-areas: "next devices" "timeline timeline" "saved saved"; }
}
.heating-grid > * { min-width: 0; margin-bottom: 0; }
.heating-grid :deep(.device-timeline), .heating-grid :deep(.panel) { margin-bottom: 0; }
.area-timeline { grid-area: timeline; }
.area-devices { grid-area: devices; }
.area-next { grid-area: next; }
.area-saved { grid-area: saved; }
</style>
