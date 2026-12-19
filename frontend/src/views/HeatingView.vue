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
import { COMING_HOURS, devicesComingNext } from '../lib/comingNext'
import { deviceLink } from '../lib/deviceLinks'
import { heatingNow } from '../lib/deviceNow'
import { controlLevel, purposeOf } from '../lib/purposes'

// Heating and cooling at a glance, laid out like the Cars page: each device
// as one row as on Home, next to them what the plan changes next; below, the
// timeline (a lane per device, the price below) and what running them at the
// right time saved.  Whether Nornwatt runs a device or only measures it, it
// is one row; a plug and the load behind it are one device.  What was learned
// and the plan of a device are on its own page.
/* eslint-disable @typescript-eslint/no-explicit-any */
const status = inject('status') as Ref<Status | null>
const all = useLiveDevices(status, { primary: true })
const live = computed(() => all.value.filter(d => purposeOf(d) === 'heating_cooling'))

const controllable = ref<any[]>([])
const loaded = ref(false)
let timer: ReturnType<typeof setInterval> | undefined
async function load() {
  try {
    controllable.value = (await fetchControllable())?.devices ?? []
  } catch { /* keep the last plan */ } finally {
    loaded.value = true
  }
}
onMounted(() => { load(); timer = setInterval(load, 60_000) })
onUnmounted(() => clearInterval(timer))
watch(planVersion, load)

const entry = (id: string) => controllable.value.find((c: any) => c.device_id === id)
const rows = computed(() => live.value.map(d => ({ row: heatingNow(d, entry(d.device_id)), to: deviceLink(d) })))
// The bars are drawn against the largest device, as on Home.
const scale = computed(() => Math.max(1000, ...rows.value.map(r => Math.abs(r.row.powerW))))

const now = ref(new Date())
watch(controllable, () => { now.value = new Date() })
const coming = computed(() => devicesComingNext(controllable.value, live.value.map(d => d.device_id), now.value))

const timelineDevices = computed(() => live.value.map(d => ({ device_id: d.device_id, category: d.category, label: d.label })))
/** The devices Nornwatt plans: only they can have saved something. */
const run = computed(() => live.value.filter(d => controlLevel(d) !== 'measured'))
const savedMembers = computed(() => run.value.map(d => ({
  id: d.device_id, label: d.label ?? d.device_id, to: deviceLink(d) + '#saved', anchor: 'saved-' + d.device_id,
})))
const empty = computed(() => loaded.value && status.value != null && !live.value.length)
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
