<script setup lang="ts">
import AnswerLine from '../components/AnswerLine.vue'
import { useAnswer } from '../composables/useAnswer'
import { RouterLink } from 'vue-router'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import { useDeviceGroup } from '../composables/useDeviceGroup'
import { batteriesComingNext, COMING_HOURS } from '../lib/comingNext'
import { batteryNow } from '../lib/deviceNow'
import { fmt } from '../lib/format'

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

// In short: what the batteries do next.
const answer = useAnswer(() => ({
  devices: batteries.value.length, next: coming.value.items[0] ?? null, loaded: planLoaded.value, now: now.value,
}))
</script>

<template>
  <div>
    <AnswerLine v-if="batteries.length" :answer="answer" />
    <div v-if="batteries.length" class="group-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-rows" :aria-label="$t('devices.batteries.title')" data-testid="batteries-rows">
        <DeviceNow v-for="b in rows" :key="b.row.id" :row="b.row" :to="b.to" :scale-w="scale" />
      </section>

      <section class="panel area-next" :aria-label="$t('devices.coming.title')" data-testid="batteries-coming-next">
        <h2>{{ $t('devices.coming.title') }}</h2>
        <ComingNextList :items="coming.items" :more="coming.more" :now="now" :loaded="planLoaded" whose="battery">
          {{ $t('devices.batteries.noneComing', { hours: fmt(COMING_HOURS, 0) }) }}
        </ComingNextList>
      </section>

      <div class="area-saved">
        <DeviceSavings group="batteries" />
      </div>
    </div>

    <div v-else-if="loaded" class="panel empty-state">
      <h2>{{ $t('devices.batteries.emptyTitle') }}</h2>
      <p>{{ $t('devices.batteries.emptyText') }}</p>
      <RouterLink class="btn btn-primary" to="/settings/devices">{{ $t('devices.openSettings') }}</RouterLink>
    </div>
  </div>
</template>
