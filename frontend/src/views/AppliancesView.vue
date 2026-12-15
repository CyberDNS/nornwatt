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
import { appliancesComingNext, COMING_HOURS } from '../lib/comingNext'
import { deviceLink } from '../lib/deviceLinks'
import { applianceNow } from '../lib/deviceNow'
import { controlLevel, purposeOf } from '../lib/purposes'

// The appliances at a glance, laid out like the Cars page: each appliance as
// one row as on Home (all of them, running or not), next to them what the
// plan changes next; below, their timeline and what running them at the right
// time saved.  A plug and the device behind it are one appliance.  Each
// appliance's own page keeps its plan, today's energy and what was learned.
/* eslint-disable @typescript-eslint/no-explicit-any */
const status = inject('status') as Ref<Status | null>
const all = useLiveDevices(status, { primary: true })
const live = computed(() => all.value.filter(d => purposeOf(d) === 'appliance'))
/** The appliances Nornwatt plans: only they can have saved something. */
const run = computed(() => live.value.filter(d => controlLevel(d) !== 'measured'))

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

const now = ref(new Date())
watch(controllable, () => { now.value = new Date() })
const entry = (id: string) => controllable.value.find(c => c.device_id === id)
const rows = computed(() => live.value.map(d => ({ row: applianceNow(d, entry(d.device_id), now.value), to: deviceLink(d) })))
// The bars are drawn against the largest appliance, at least 1 kW (as on Home).
const scale = computed(() => Math.max(1000, ...rows.value.map(r => Math.abs(r.row.powerW))))
const coming = computed(() => appliancesComingNext(controllable.value, run.value.map(d => d.device_id), now.value))

const timelineDevices = computed(() => live.value.map(d => ({ device_id: d.device_id, category: d.category, label: d.label })))
const savedMembers = computed(() => run.value.map(d => ({
  id: d.device_id, label: d.label ?? d.device_id, to: deviceLink(d) + '#saved', anchor: 'saved-' + d.device_id,
})))
const empty = computed(() => loaded.value && status.value != null && !live.value.length)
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
