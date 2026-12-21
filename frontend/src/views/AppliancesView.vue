<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import { useDeviceGroup } from '../composables/useDeviceGroup'
import { appliancesComingNext, COMING_HOURS } from '../lib/comingNext'
import { applianceNow } from '../lib/deviceNow'
import { purposeOf } from '../lib/purposes'

// The appliances at a glance, laid out like the Cars page: each appliance as
// one row as on Home (all of them, running or not), next to them what the
// plan changes next; below, their timeline and what running them at the right
// time saved.  A plug and the device behind it are one appliance.  Each
// appliance's own page keeps its plan, today's energy and what was learned.
const {
  live, planned: run, rows, scale, coming, timelineDevices, savedMembers, now, planLoaded: loaded, statusLoaded,
} = useDeviceGroup({
  filter: d => purposeOf(d) === 'appliance',
  nowRow: applianceNow,
  comingNext: (entries, ids, now) => appliancesComingNext(entries, ids.planned, now),
})
const empty = computed(() => loaded.value && statusLoaded.value && !live.value.length)
</script>

<template>
  <div>
    <div v-if="live.length" class="appliances-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-rows" aria-label="Appliances" data-testid="appliances-rows">
        <DeviceNow v-for="a in rows" :key="a.row.id" :row="a.row" :to="a.to" :scale-w="scale" />
      </section>

      <section class="panel area-next" aria-label="Coming next" data-testid="appliances-coming-next">
        <h2>Coming next</h2>
        <p v-if="!run.length" class="panel-hint" style="margin:0" data-testid="coming-none">
          Nornwatt only measures these appliances, so there is nothing planned.
        </p>
        <ComingNextList v-else :items="coming.items" :more="coming.more" :now="now" :loaded="loaded" whose="each appliance's">
          No appliance is planned to change in the next {{ COMING_HOURS }} hours.
        </ComingNextList>
      </section>

      <div class="area-saved">
        <DeviceSavings v-if="run.length" :members="savedMembers" />
        <p v-else class="section-note" data-testid="appliances-savings-none">
          <b>What they saved:</b> Nornwatt only measures these devices. It decides nothing here, so there is nothing it
          could have saved.
        </p>
      </div>
    </div>

    <div v-if="empty" class="panel empty-state">
      <h2>No appliances yet</h2>
      <p>Add the consumers of the house that have their own meter or plug, so their consumption is forecast one by one.</p>
      <RouterLink class="btn btn-primary" to="/settings/devices">Open device settings</RouterLink>
    </div>
  </div>
</template>

<style scoped>
/* The glance first: a phone reads the appliances, what comes next, the
   timeline, the savings; a desktop puts what comes next on the left. */
.appliances-grid { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "rows" "next" "timeline" "saved"; }
@media (min-width: 1000px) {
  .appliances-grid { grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr); align-items: start;
    grid-template-areas: "next rows" "timeline timeline" "saved saved"; }
}
.appliances-grid > * { min-width: 0; margin-bottom: 0; }
.appliances-grid :deep(.device-timeline), .appliances-grid :deep(.panel) { margin-bottom: 0; }
.area-timeline { grid-area: timeline; }
.area-rows { grid-area: rows; }
.area-next { grid-area: next; }
.area-saved { grid-area: saved; }
</style>
