<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '../composables/usePowerFlow'
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchControllable } from '../api.js'
import ControllableDeviceCard from '../components/ControllableDeviceCard.vue'
import DeviceCard from '../components/DeviceCard.vue'
import DeviceSavings from '../components/DeviceSavings.vue'
import DeviceTimeline from '../components/DeviceTimeline.vue'
import TimeSection from '../components/TimeSection.vue'
import { useDeviceEnergy } from '../composables/useDeviceEnergy'
import { useLiveDevices } from '../composables/useLiveDevices'
import { planVersion } from '../composables/useStatus.js'
import { deviceLink } from '../lib/deviceLinks'
import { energyLine } from '../lib/energy'
import { fmt } from '../lib/format'
import { controlLevel, purposeOf } from '../lib/purposes'

// The devices with one purpose (heating and cooling, appliances), whether
// Nornwatt runs them or only measures them: their timeline on top (together
// and each one), then in the order of time like every device page: what each
// does now, what is planned (future), what running them at the right time
// saved (past).
// A plug and the device behind it are one device.
const props = defineProps<{ purpose: 'heating_cooling' | 'appliance' }>()

const status = inject('status') as Ref<Status | null>
// The same component shows both pages: the list has to follow the purpose
// when the route changes, not keep the one the component was created with.
const all = useLiveDevices(status, { primary: true })
const live = computed(() => all.value.filter(d => purposeOf(d) === props.purpose))
const { today } = useDeviceEnergy()
const timelineDevices = computed(() => live.value.map(d => ({ device_id: d.device_id, category: d.category, label: d.label })))
/** The devices Nornwatt plans: only they can have saved something. */
const run = computed(() => live.value.filter(d => controlLevel(d) !== 'measured'))

const savedMembers = computed(() => run.value.map(d => ({
  id: d.device_id, label: d.label ?? d.device_id, to: deviceLink(d) + '#saved', anchor: 'saved-' + d.device_id,
})))

/* eslint-disable @typescript-eslint/no-explicit-any */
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

const planned = computed(() => controllable.value.filter(p => live.value.some(d => d.device_id === p.device_id)))
const planOf = (id: string) => controllable.value.find(p => p.device_id === id)
const labelOf = (id: string | null | undefined) =>
  (status.value?.devices ?? []).find(d => d.device_id === id)?.label ?? id

/** What the device says about itself: its temperature, and the plug it is switched through. */
function note(d: { device_id: string, controlled_by?: string | null }): string | null {
  const p = planOf(d.device_id)
  const parts = [
    p?.current_value != null ? `${fmt(p.current_value, 1)} ${p.unit ?? ''}`.trim() : null,
    d.controlled_by ? `through ${labelOf(d.controlled_by)}` : null,
  ].filter(Boolean)
  return parts.length ? parts.join(' · ') : null
}

const WORDS = {
  heating_cooling: {
    plan: 'When each load is planned to run. Loads with a temperature band run when electricity is cheap or PV is available, and always before the temperature leaves the band.',
    past: 'what they consumed and what running them at the right time saved',
    emptyTitle: 'No heating or cooling yet',
    empty: 'Add a heater, a boiler or an air conditioner, or mark a consumer (a heat pump that is only measured) as heating or cooling in its settings.',
  },
  appliance: {
    plan: 'When each load is planned to run.',
    past: 'what they consumed',
    emptyTitle: 'No appliances yet',
    empty: 'Add the consumers of the house that have their own meter or plug, so their consumption is forecast one by one.',
  },
}
const words = computed(() => WORDS[props.purpose])
const empty = computed(() => loaded.value && status.value != null && !live.value.length)
</script>

<template>
  <div>
    <template v-if="live.length">
      <DeviceTimeline :devices="timelineDevices" />

      <TimeSection when="now">
        <div class="dev-cards full">
          <DeviceCard
            v-for="d in live" :key="d.device_id" :device="d" :to="deviceLink(d)" :note="note(d)"
            :today="energyLine(d.category, today[d.device_id])" class="bg-card"
          />
        </div>
      </TimeSection>

      <TimeSection when="future" hint="what is planned and expected">
        <div v-if="planned.length" class="full panel" data-testid="purpose-plan">
          <h3>Plan</h3>
          <p class="panel-hint">{{ words.plan }}</p>
          <div class="ctrl-list">
            <ControllableDeviceCard v-for="d in planned" :key="d.device_id" :device="d" :to="deviceLink(d)" :chart="false" />
          </div>
        </div>
        <p v-else class="section-note" data-testid="purpose-plan-none">
          Nornwatt plans none of these devices. What they are expected to consume is in the timeline above
          (the layer "Expected consumption").
        </p>
      </TimeSection>

      <TimeSection when="past" :hint="run.length ? words.past : 'what they consumed'">
        <DeviceSavings v-if="run.length" :members="savedMembers" />
        <p v-if="!run.length" class="section-note" data-testid="purpose-savings-none">
          <b>What they saved:</b> Nornwatt only measures these devices. It decides nothing here, so there is nothing it
          could have saved.
        </p>
        <p class="footnote">What was learned about each device is on its page.</p>
      </TimeSection>
    </template>

    <div v-if="empty" class="panel empty-state">
      <h2>{{ words.emptyTitle }}</h2>
      <p>{{ words.empty }}</p>
      <RouterLink class="btn btn-primary" to="/settings/devices">Open device settings</RouterLink>
    </div>
  </div>
</template>
