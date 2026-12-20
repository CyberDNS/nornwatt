<script setup lang="ts">
import { computed, inject, nextTick, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { fetchLearned } from '../api.js'
import ControllableDeviceCard from '../components/ControllableDeviceCard.vue'
import DeviceControls from '../components/DeviceControls.vue'
import DeviceSavings from '../components/DeviceSavings.vue'
import DeviceTimeline from '../components/DeviceTimeline.vue'
import DayTypeTargets from '../components/DayTypeTargets.vue'
import EvCard from '../components/EvCard.vue'
import JourneyBreakdown from '../components/JourneyBreakdown.vue'
import LearnedModel from '../components/LearnedModel.vue'
import TimeSection from '../components/TimeSection.vue'
import { useCars } from '../composables/useCars'
import { usePageTitle } from '../composables/usePageTitle'
import { planning } from '../composables/useStatus.js'
import { chargerOf } from '../stores/inventory'
import { learnedTitle } from '../lib/learned'

// One car: #/cars/<vehicle>, matched by vehicle id or label, case-insensitively.
// The same page as every device: its timeline on top (its charging, measured
// at its charger, its charge level and target), then now, future, past.
// Also what an iframe in a Home Assistant dashboard shows (…?embed=1): there
// only the car and its charging plan.
const route = useRoute()
const embed = inject('embed', computed(() => false))
const refreshStatus = inject('refresh', async () => {}) as () => Promise<void>
const { cars, chargers, loaded, refresh, planOf } = useCars()

const wanted = computed(() => String(route.params.vehicle ?? '').trim().toLowerCase())
const car = computed(() => cars.value.find(e =>
  e.vehicle_id.toLowerCase() === wanted.value || e.label?.toLowerCase() === wanted.value))
const plan = computed(() => car.value && planOf(car.value.vehicle_id))
// The charger of the car: where it is plugged in, else the one it is the
// default car of.  Its power is the car's charging history, and the savings
// are kept per charger.
const charger = computed(() => (car.value
  ? chargers.value.find(c => c.charger_id === car.value.charger_id)
    ?? chargers.value.find(c => c.default_vehicle === car.value.vehicle_id)
    ?? chargerOf(car.value.vehicle_id)
  : null))
// The savings group is the charger this car is the default car of.
const savingsGroup = computed(() =>
  chargers.value.find(c => c.default_vehicle === car.value?.vehicle_id)?.charger_id ?? null)
const timelineDevices = computed(() => (car.value
  ? [{ device_id: car.value.vehicle_id, category: 'vehicle', label: car.value.label }]
  : []))

// What was learned about the car: its driving habits.
/* eslint-disable @typescript-eslint/no-explicit-any */
const learned = ref<any[]>([])
const learnedLoaded = ref(false)
async function loadLearned(id: string | undefined) {
  if (!id) return
  try {
    learned.value = (await fetchLearned({ deviceId: id })).filter((i: any) => i.device_id === id)
  } catch { /* the section says that nothing is learned */ }
  learnedLoaded.value = true
  // A link from the Learning overview points at this section.
  if (route.hash === '#learned' && learned.value.length) {
    await nextTick()
    document.getElementById('learned')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}
watch(() => (embed.value ? undefined : car.value?.vehicle_id), loadLearned, { immediate: true })

// The car's coming journeys, in a card above the day strip.
const journeys = computed(() => (car.value?.journeys ?? []) as any[])

usePageTitle(() => car.value?.label ?? (loaded.value ? 'Unknown car' : ''), [{ title: 'Cars', to: '/cars' }])
</script>

<template>
  <div>
    <!-- Without the header (embed mode) the page says itself that a new plan is on its way. -->
    <transition name="fade">
      <p v-if="embed && planning" class="plan-busy" style="margin-bottom:8px">
        <span class="spinner" /> Recalculating plan…
      </p>
    </transition>

    <!-- An embedded car card stays what it was: the car and its charging plan. -->
    <template v-if="car && embed">
      <div class="full">
        <EvCard :key="car.vehicle_id" :ev="car" :chargers="chargers" @refresh="refresh" />
      </div>
      <div v-if="plan" class="full panel">
        <h2>Charging plan</h2>
        <div class="ctrl-list">
          <ControllableDeviceCard :device="plan" />
        </div>
      </div>
    </template>

    <template v-else-if="car">
      <DeviceTimeline :devices="timelineDevices" />
      <p v-if="charger" class="footnote" style="margin:-14px 2px 18px">
        Charging power as measured at
        <RouterLink class="section-link" :to="'/devices/' + encodeURIComponent(charger.charger_id)">{{ charger.label }} ›</RouterLink>
      </p>

      <TimeSection when="now">
        <div class="full">
          <EvCard :key="car.vehicle_id" :ev="car" :chargers="chargers" @refresh="refresh">
            <template v-if="journeys.length" #above-days>
              <div class="journey-card" data-testid="journey-card">
                <h3>{{ journeys.length === 1 ? 'Journey' : 'Journeys' }}</h3>
                <JourneyBreakdown v-for="j in journeys" :key="j.date" :vehicle-id="car.vehicle_id"
                                  :journey="j" @saved="refresh" />
              </div>
            </template>
          </EvCard>
        </div>
        <DeviceControls :device-id="car.vehicle_id" @changed="refreshStatus(); refresh()" />
      </TimeSection>

      <TimeSection when="future" hint="what is planned and expected">
        <div v-if="plan" class="full panel" data-testid="device-plan">
          <h3>Charging plan</h3>
          <div class="ctrl-list">
            <ControllableDeviceCard :device="plan" :chart="false" />
          </div>
        </div>
        <p v-else class="section-note">No charging plan yet.</p>
        <div v-if="(car.next_days ?? []).some((d: any) => d.day_type)"
             class="full panel" data-testid="day-type-targets-card">
          <h3>Charge target by day type</h3>
          <DayTypeTargets :vehicle-id="car.vehicle_id" @saved="refresh" />
        </div>
      </TimeSection>

      <TimeSection when="past" hint="what happened and what was learned from it">
        <DeviceSavings
          :group="savingsGroup"
          reason="savings are kept per charger, under its default car. This car is no charger's default car, so its charging counts for the car that is."
        />
        <div v-for="item in learned" id="learned" :key="item.id" class="full panel">
          <h3>What was learned<span class="link-row-sub"> · {{ learnedTitle(item) }}</span></h3>
          <LearnedModel :item="item" part="learned" @refresh="loadLearned(car.vehicle_id)" />
        </div>
        <p v-if="learnedLoaded && !learned.length" class="section-note" data-testid="device-learned-none">
          <b>What was learned:</b> nothing yet. Nornwatt learns the car's driving habits from its SoC once
          it has a capacity and a SoC with history.
        </p>
      </TimeSection>
    </template>

    <div v-else-if="loaded" class="panel empty-state">
      <h2>Unknown car “{{ route.params.vehicle }}”</h2>
      <p v-if="cars.length">Available: {{ cars.map(e => e.vehicle_id).join(', ') }}</p>
      <RouterLink v-if="!embed" class="btn btn-neutral" to="/cars">All cars</RouterLink>
    </div>
  </div>
</template>

<style scoped>
.journey-card {
  border: 1px solid #b45309; border-radius: 8px; padding: 10px 12px;
  background: color-mix(in srgb, #b45309 5%, var(--card));
}
.journey-card h3 { margin: 0 0 8px; font-size: .9rem; }
</style>
