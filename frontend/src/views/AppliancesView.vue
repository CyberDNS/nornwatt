<script setup lang="ts">
import AnswerLine from '../components/AnswerLine.vue'
import { useAnswer } from '../composables/useAnswer'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import { useDeviceGroup } from '../composables/useDeviceGroup'
import { appliancesComingNext, COMING_HOURS } from '../lib/comingNext'
import { applianceNow } from '../lib/deviceNow'
import { fmt } from '../lib/format'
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

// In short: what the plan changes next, or that Nornwatt only watches them.
const answer = useAnswer(() => ({
  devices: live.value.length, next: coming.value.items[0] ?? null, loaded: loaded.value, now: now.value,
  watched: !run.value.length,
}))
</script>

<template>
  <div>
    <AnswerLine v-if="live.length" :answer="answer" />
    <div v-if="live.length" class="appliances-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-rows" :aria-label="$t('devices.appliances.title')" data-testid="appliances-rows">
        <DeviceNow v-for="a in rows" :key="a.row.id" :row="a.row" :to="a.to" :scale-w="scale" />
      </section>

      <section class="panel area-next" :aria-label="$t('devices.coming.title')" data-testid="appliances-coming-next">
        <h2>{{ $t('devices.coming.title') }}</h2>
        <p v-if="!run.length" class="panel-hint" style="margin:0" data-testid="coming-none">
          {{ $t('devices.appliances.nonePlanned') }}
        </p>
        <ComingNextList v-else :items="coming.items" :more="coming.more" :now="now" :loaded="loaded" whose="appliance">
          {{ $t('devices.appliances.noneComing', { hours: fmt(COMING_HOURS, 0) }) }}
        </ComingNextList>
      </section>

      <div class="area-saved">
        <DeviceSavings v-if="run.length" :members="savedMembers" />
        <p v-else class="section-note" data-testid="appliances-savings-none">
          <b>{{ $t('devices.savedTheyLead') }}</b> {{ $t('devices.onlyMeasuredThese') }}
        </p>
      </div>
    </div>

    <div v-if="empty" class="panel empty-state">
      <h2>{{ $t('devices.appliances.emptyTitle') }}</h2>
      <p>{{ $t('devices.appliances.emptyText') }}</p>
      <RouterLink class="btn btn-primary" to="/settings/devices">{{ $t('devices.openSettings') }}</RouterLink>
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
