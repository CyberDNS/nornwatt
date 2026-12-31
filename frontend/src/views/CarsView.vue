<script setup lang="ts">
import AnswerLine from '../components/AnswerLine.vue'
import InfoHint from '../components/InfoHint.vue'
import { useAnswer } from '../composables/useAnswer'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import CarRow from '../components/cars/CarRow.vue'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceSavings from '../components/savings/DeviceSavings.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import GuestCard from '../components/cars/GuestCard.vue'
import { carLink, useCarRows } from '../composables/useCarRows'
import { useCars } from '../composables/useCars'
import { useControllable } from '../composables/useControllable'
import { carsComingNext, COMING_HOURS } from '../lib/comingNext'
import { injectStatus } from '../composables/useStatus'
import { fmt } from '../lib/format'

// The cars at a glance, like Home: each car as one row as on Home with its
// charger and "charge now", the guest car, and next to them what the cars do
// next; below, their timeline (a lane per car, the price below) and what
// charging at the right time saved.  Targets, the weekly plan and the charging plan are on each car's
// own page.
const status = injectStatus()
const { cars, chargers, controllable, loaded, refresh } = useCars()
const { carRows, guest } = useCarRows(status, cars, chargers, controllable)

const { now } = useControllable()
const coming = computed(() => carsComingNext(controllable.value, now.value))

// Savings are kept per charger, under its default car.
const saved = computed(() => cars.value
  .flatMap((c) => {
    const group = chargers.value.find(ch => ch.default_vehicle === c.vehicle_id)?.charger_id
    return group ? [{ car: c, group }] : []
  }))
const savedMembers = computed(() => saved.value.map(s => ({
  id: s.group, label: s.car.label ?? s.car.vehicle_id, to: carLink(s.car.vehicle_id) + '#saved', anchor: 'saved-' + s.car.vehicle_id,
})))
const timelineDevices = computed(() => cars.value.map(c => ({ device_id: c.vehicle_id, category: 'vehicle', label: c.label })))

// In short: what the cars do next.
const answer = useAnswer(() => ({
  devices: cars.value.length, next: coming.value.items[0] ?? null, loaded: loaded.value, now: now.value,
}))
</script>

<template>
  <div>
    <AnswerLine v-if="cars.length" :answer="answer" />
    <div v-if="cars.length" class="group-grid">
      <DeviceTimeline :devices="timelineDevices" class="area-timeline" />

      <section class="panel area-rows" :aria-label="$t('cars.overview.rowsLabel')" data-testid="cars-rows">
        <CarRow
          v-for="c in carRows" :key="c.ev.vehicle_id" :ev="c.ev" :row="c.row" :to="c.to" :chargers="chargers"
          @refresh="refresh"
        />
        <GuestCard v-if="guest" :chargers="chargers" :row="guest.row" @refresh="refresh" />
      </section>

      <section class="panel area-next" :aria-label="$t('cars.overview.comingNext')" data-testid="cars-coming-next">
        <h2>{{ $t('cars.overview.comingNext') }}</h2>
        <ComingNextList :items="coming.items" :more="coming.more" :now="now" :loaded="loaded" whose="car">
          {{ $t('cars.overview.nothingComing', { n: fmt(COMING_HOURS) }, COMING_HOURS) }}
        </ComingNextList>
      </section>

      <div class="area-saved">
        <DeviceSavings v-if="saved.length" :members="savedMembers" />
        <p v-else class="section-note">
          {{ $t('cars.overview.savingsNone') }} <InfoHint>{{ $t('cars.overview.savingsHint') }}</InfoHint>
        </p>
      </div>
    </div>

    <template v-else-if="loaded">
      <div class="panel empty-state">
        <h2>{{ $t('cars.overview.emptyTitle') }}</h2>
        <p>{{ $t('cars.overview.emptyText') }}</p>
        <RouterLink class="btn btn-primary" to="/settings/devices">{{ $t('cars.overview.openSettings') }}</RouterLink>
      </div>
      <section v-if="guest" class="panel mt-3" :aria-label="$t('cars.overview.guestLabel')" data-testid="cars-rows">
        <GuestCard :chargers="chargers" :row="guest.row" @refresh="refresh" />
      </section>
    </template>
  </div>
</template>
