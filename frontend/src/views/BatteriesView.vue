<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '../composables/usePowerFlow'
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchControllable } from '../api.js'
import ComingNextList from '../components/ComingNextList.vue'
import DeviceNow from '../components/DeviceNow.vue'
import DeviceSavings from '../components/DeviceSavings.vue'
import DeviceTimeline from '../components/DeviceTimeline.vue'
import { useLiveDevices } from '../composables/useLiveDevices'
import { planVersion } from '../composables/useStatus.js'
import { batteriesComingNext, COMING_HOURS, isBattery } from '../lib/comingNext'
import { deviceLink } from '../lib/deviceLinks'
import { batteryNow } from '../lib/deviceNow'

// The batteries at a glance, like the Cars page: each battery as one row as
// on Home, and next to them what the batteries do next; below, their timeline
// (together and a lane each, the price below) and what they saved.  What is
// stored and what it cost is on each battery's own page.
/* eslint-disable @typescript-eslint/no-explicit-any */
const status = inject('status') as Ref<Status | null>
const batteries = useLiveDevices(status, { categories: ['battery'], primary: true })

// The plan of each battery (/api/controllable): every minute and the moment
// the server publishes a new plan.
const controllable = ref<any[]>([])
const planLoaded = ref(false)
const now = ref(new Date())
let timer: ReturnType<typeof setInterval> | undefined
async function loadPlan() {
  try {
    controllable.value = ((await fetchControllable())?.devices ?? []).filter(isBattery)
  } catch { /* keep the last plan */ } finally {
    planLoaded.value = true
    now.value = new Date()
  }
}
onMounted(() => { loadPlan(); timer = setInterval(loadPlan, 60_000) })
onUnmounted(() => clearInterval(timer))
watch(planVersion, loadPlan)

const entry = (id: string) => controllable.value.find((c: any) => c.device_id === id)
const rows = computed(() => batteries.value.map(d => ({ row: batteryNow(d, entry(d.device_id)), to: deviceLink(d) })))
/** What a battery without its own maximum is drawn against: the largest of them, at least 1 kW. */
const scale = computed(() => Math.max(1000, ...rows.value.map(r => Math.abs(r.row.powerW))))
const coming = computed(() => batteriesComingNext(controllable.value, now.value))
const timelineDevices = computed(() => batteries.value.map(d => ({ device_id: d.device_id, category: d.category, label: d.label })))
const loaded = computed(() => status.value != null)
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
