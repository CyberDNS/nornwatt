<script setup lang="ts">
import type { LearnedItem } from '../api'
import { computed, inject, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { fetchLearned } from '../api'
import { isDeviceModel } from '../lib/learned/types'
import AnswerLine from '../components/AnswerLine.vue'
import InfoHint from '../components/InfoHint.vue'
import ControllableDeviceCard from '../components/devices/ControllableDeviceCard.vue'
import DeviceControls from '../components/devices/DeviceControls.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import DayTypeTargets from '../components/cars/DayTypeTargets.vue'
import EvCard from '../components/cars/EvCard.vue'
import JourneyBreakdown from '../components/cars/JourneyBreakdown.vue'
import TimeSection from '../components/TimeSection.vue'
import { useCars } from '../composables/useCars'
import { useAnswer } from '../composables/useAnswer'
import { useControllable } from '../composables/useControllable'
import { comingNext } from '../lib/comingNext'
import { usePageTitle } from '../composables/usePageTitle'
import { planning } from '../stores/status'
import { chargerOf } from '../stores/inventory'
import { detailsLink, learningLine } from '../lib/deviceDetails'
import { injectRefresh } from '../composables/useStatus'
import { t } from '../i18n'

// One car: #/cars/<vehicle>, matched by vehicle id or label, case-insensitively.
// The same page as every device: its timeline on top (its charging, measured
// at its charger, its charge level and target), then now, future, past.
// Also what an iframe in a Home Assistant dashboard shows (…?embed=1): there
// only the car and its charging plan.
const route = useRoute()
const embed = inject('embed', computed(() => false))
const refreshStatus = injectRefresh()
const { cars, chargers, loaded, refresh, planOf } = useCars()

const wanted = computed(() => String(route.params.vehicle ?? '').trim().toLowerCase())
const car = computed(() => cars.value.find(e =>
  e.vehicle_id.toLowerCase() === wanted.value || e.label?.toLowerCase() === wanted.value))
const plan = computed(() => car.value && planOf(car.value.vehicle_id))
// In short: what the car's charging does next.
const { now: planNow } = useControllable()
const answer = useAnswer(() => ({
  devices: 1,
  next: plan.value ? comingNext([plan.value], planNow.value, 24, 1).items[0] ?? null : null,
  loaded: loaded.value,
  now: planNow.value,
}))
// The charger of the car: where it is plugged in, else the one it is the
// default car of.  Its power is the car's charging history, and the savings
// are kept per charger.
const charger = computed(() => (car.value ? chargerOf(car.value.vehicle_id) : null))
// The savings group is the charger this car is the default car of.
const savingsGroup = computed(() =>
  chargers.value.find(c => c.default_vehicle === car.value?.vehicle_id)?.charger_id ?? null)
const timelineDevices = computed(() => (car.value
  ? [{ device_id: car.value.vehicle_id, category: 'vehicle', label: car.value.label }]
  : []))

// What was learned about the car: its driving habits.
const learned = ref<LearnedItem[]>([])
const learnedLoaded = ref(false)
async function loadLearned(id: string | undefined) {
  if (!id) return
  try {
    learned.value = (await fetchLearned({ deviceId: id })).filter(isDeviceModel).filter(i => i.device_id === id)
  } catch { /* the section says that nothing is learned */ }
  learnedLoaded.value = true
}
// The details are one step away, on the car's page under Learning.
const learnedText = computed(() => learningLine(learned.value))
watch(() => (embed.value ? undefined : car.value?.vehicle_id), loadLearned, { immediate: true })

// The car's coming journeys, in a card above the day strip.
const journeys = computed(() => car.value?.journeys ?? [])

usePageTitle(() => car.value?.label ?? (loaded.value ? t('cars.car.unknownTitle') : ''), () => [{ title: t('cars.car.crumb'), to: '/cars' }])
</script>

<template>
  <div>
    <!-- Without the header (embed mode) the page says itself that a new plan is on its way. -->
    <transition name="fade">
      <p v-if="embed && planning" class="plan-busy" style="margin-bottom:8px">
        <span class="spinner" /> {{ $t('cars.car.recalculating') }}
      </p>
    </transition>

    <!-- An embedded car card stays what it was: the car and its charging plan. -->
    <template v-if="car && embed">
      <div class="full">
        <EvCard :key="car.vehicle_id" :ev="car" :chargers="chargers" @refresh="refresh" />
      </div>
      <div v-if="plan" class="full panel">
        <h2>{{ $t('cars.car.chargingPlan') }}</h2>
        <div class="ctrl-list">
          <ControllableDeviceCard :device="plan" />
        </div>
      </div>
    </template>

    <template v-else-if="car">
      <AnswerLine :answer="answer" />
      <DeviceTimeline :devices="timelineDevices" />
      <p v-if="charger" class="footnote" style="margin:-14px 2px 18px">
        <i18n-t keypath="cars.car.measuredAt" scope="global">
          <template #charger>
            <RouterLink class="section-link" :to="'/devices/' + encodeURIComponent(charger.charger_id)">{{ charger.label }} ›</RouterLink>
          </template>
        </i18n-t>
      </p>

      <TimeSection when="now">
        <div class="full">
          <EvCard :key="car.vehicle_id" :ev="car" :chargers="chargers" @refresh="refresh">
            <template v-if="journeys.length" #above-days>
              <div class="journey-card" data-testid="journey-card">
                <h3>{{ $t('cars.car.journeys', journeys.length) }}</h3>
                <JourneyBreakdown v-for="j in journeys" :key="j.date" :vehicle-id="car.vehicle_id"
                                  :journey="j" @saved="refresh" />
              </div>
            </template>
          </EvCard>
        </div>
        <DeviceControls :device-id="car.vehicle_id" @changed="refreshStatus(); refresh()" />
      </TimeSection>

      <TimeSection when="future">
        <div v-if="plan" class="full panel" data-testid="device-plan">
          <h3>{{ $t('cars.car.chargingPlan') }}</h3>
          <div class="ctrl-list">
            <ControllableDeviceCard :device="plan" :chart="false" />
          </div>
        </div>
        <p v-else class="section-note">{{ $t('cars.car.noPlan') }}</p>
        <div v-if="(car.next_days ?? []).some(d => d.day_type)"
             class="full panel" data-testid="day-type-targets-card">
          <h3>{{ $t('cars.car.dayTypeTargets') }} <InfoHint>{{ $t('cars.dayTypes.hint') }}</InfoHint></h3>
          <DayTypeTargets :vehicle-id="car.vehicle_id" @saved="refresh" />
        </div>
      </TimeSection>

      <TimeSection when="past">
        <DeviceSavings
          :group="savingsGroup ?? undefined"
          :reason="$t('cars.car.savingsReason')"
          :reason-hint="$t('cars.car.savingsHint')"
        />
        <p v-if="learnedLoaded && learnedText" id="learned" class="section-note" data-testid="device-learned-line">
          <b>{{ $t('cars.car.learnedLabel') }}</b> {{ learnedText }}
          <RouterLink class="section-link" :to="detailsLink(car.vehicle_id)" data-testid="details-link">{{ $t('learning.details.link') }}</RouterLink>
        </p>
        <p v-else-if="learnedLoaded" class="section-note" data-testid="device-learned-none">
          <i18n-t keypath="cars.car.learnedNone" scope="global">
            <template #label><b>{{ $t('cars.car.learnedLabel') }}</b></template>
          </i18n-t>
          <InfoHint>{{ $t('cars.car.learnedHint') }}</InfoHint>
          <RouterLink class="section-link" :to="detailsLink(car.vehicle_id)" data-testid="details-link">{{ $t('learning.details.link') }}</RouterLink>
        </p>
      </TimeSection>
    </template>

    <div v-else-if="loaded" class="panel empty-state">
      <h2>{{ $t('cars.car.unknown', { vehicle: String(route.params.vehicle) }) }}</h2>
      <p v-if="cars.length">{{ $t('cars.car.available', { list: cars.map(e => e.vehicle_id).join(', ') }) }}</p>
      <RouterLink v-if="!embed" class="btn btn-neutral" to="/cars">{{ $t('cars.car.allCars') }}</RouterLink>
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
