<script setup lang="ts">
// One planned journey of a car (core/journeys): the numbers behind its
// charge target, and what the user can set for it — the distance (asked for
// when the title has none), one way or there and back, and the departure.
import { computed, ref, watch } from 'vue'
import { clearEvJourney, readableError, setEvJourney } from '../../api'
import { dayNote, distanceText, journeyLines, reachText, type Journey } from '../../lib/journey'
import { distanceUnit, fmt, fmtDayDate, fmtDistance, fmtHhmm } from '../../lib/format'
import { localDay } from '../../lib/plotTime'
import NumberInput from '../NumberInput.vue'

const props = defineProps<{ vehicleId: string, journey: Journey }>()
const emit = defineEmits<{ saved: [] }>()

const distance = ref<number | null>(null)
const roundTrip = ref(true)
const departure = ref('')
const busy = ref(false)
const error = ref('')

function reset() {
  distance.value = props.journey.distance_km
  roundTrip.value = props.journey.round_trip
  departure.value = props.journey.departure_hhmm
}
watch(() => props.journey, reset, { immediate: true })

const lines = computed(() => journeyLines(props.journey))
const reach = computed(() => reachText(props.journey))
const note = computed(() => dayNote(props.journey))
const entered = computed(() => {
  const e = props.journey.entry
  return !!e && (e.distance_km != null || e.round_trip != null || e.departure != null)
})
const dirty = computed(() => distance.value !== props.journey.distance_km
  || roundTrip.value !== props.journey.round_trip || departure.value !== props.journey.departure_hhmm)
const when = computed(() => {
  const day = fmtDayDate(localDay(props.journey.date))
  if (!props.journey.multi_day) return day
  return `${day} – ${fmtDayDate(props.journey.back)}`
})

async function save() {
  busy.value = true
  error.value = ''
  try {
    const j = props.journey
    // Only what differs from the event is stored: a later change of the
    // event's title or time still counts for the rest.
    await setEvJourney(props.vehicleId, j.date, {
      distance_km: distance.value != null && distance.value !== j.title_distance_km ? Number(distance.value) : null,
      // The default: there and back for a one-day event, one way for a longer one.
      round_trip: roundTrip.value !== !j.multi_day ? roundTrip.value : null,
      departure: departure.value !== j.departure_hhmm || j.departure_source === 'entered' ? departure.value : null,
    })
    emit('saved')
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = false
  }
}

async function forget() {
  busy.value = true
  error.value = ''
  try {
    await clearEvJourney(props.vehicleId, props.journey.date)
    emit('saved')
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="journey" data-testid="journey">
    <div class="journey-head">
      <span class="journey-when">{{ when }}</span>
      <span v-if="journey.title" class="journey-title">{{ journey.title }}</span>
      <span v-if="!journey.complete" class="pill pill-warn" data-testid="journey-incomplete">{{ $t('cars.journey.distanceMissing') }}</span>
      <span v-else-if="journey.target_soc_pct != null" class="journey-target">
        {{ $t('cars.journey.target', { pct: fmt(journey.target_soc_pct), time: fmtHhmm(journey.departure_hhmm) }) }}
      </span>
    </div>

    <p v-if="!journey.complete" class="journey-ask">
      {{ $t('cars.journey.ask') }}
    </p>

    <dl class="journey-lines">
      <template v-for="line in lines" :key="line.label">
        <dt>{{ line.label }}</dt>
        <dd>
          <b>{{ line.value }}</b>
          <span v-if="line.note" class="journey-note">{{ line.note }}</span>
        </dd>
      </template>
    </dl>
    <p v-if="reach" :class="['journey-reach', { bad: journey.reach && !journey.reach.reachable }]"
       data-testid="journey-reach">{{ reach }}</p>
    <p v-if="note" class="journey-reach">{{ note }}</p>

    <div class="journey-edit">
      <label class="journey-field">
        <span>{{ $t('cars.journey.distance') }}</span>
        <NumberInput v-model="distance" quantity="distance" :decimals="1" :placeholder="distanceUnit()"
                     :disabled="busy" data-testid="journey-distance" /> {{ distanceUnit() }}
      </label>
      <div class="journey-switch" role="group" :aria-label="$t('cars.journey.covered')">
        <button type="button" :class="['btn', roundTrip ? 'btn-neutral' : 'btn-primary']" :disabled="busy"
                data-testid="journey-one-way" @click="roundTrip = false">{{ $t('cars.journey.oneWay') }}</button>
        <button type="button" :class="['btn', roundTrip ? 'btn-primary' : 'btn-neutral']" :disabled="busy"
                data-testid="journey-round-trip" @click="roundTrip = true">{{ $t('cars.journey.roundTrip') }}</button>
      </div>
      <label class="journey-field">
        <span>{{ $t('cars.journey.departure') }}</span>
        <input v-model="departure" type="time" :disabled="busy" />
      </label>
      <button class="btn btn-primary" :disabled="busy || !dirty || !distance" data-testid="journey-save"
              @click="save">{{ $t('cars.journey.save') }}</button>
      <button v-if="entered" class="btn btn-neutral" :disabled="busy" @click="forget">{{ $t('cars.journey.useEvent') }}</button>
    </div>
    <p v-if="distanceText(journey) == null && distance" class="journey-note">
      {{ roundTrip
        ? $t('cars.journey.roundTripNote', { distance: fmtDistance(distance, 1), total: fmtDistance(distance * 2, 1) })
        : $t('cars.journey.oneWayNote', { distance: fmtDistance(distance, 1) }) }}
    </p>
    <p v-if="error" class="ev-error">{{ error }}</p>
  </div>
</template>

<style scoped>
.journey { display: flex; flex-direction: column; gap: 8px; }
.journey + .journey { border-top: 1px solid var(--border); padding-top: 12px; margin-top: 4px; }
.journey-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; }
.journey-when { font-weight: 700; }
.journey-title { color: var(--muted-foreground); }
.journey-target { margin-left: auto; font-weight: 700; color: var(--primary); }
.journey-ask { margin: 0; font-size: .85rem; }
.journey-lines {
  display: grid; grid-template-columns: max-content 1fr; gap: 4px 14px; margin: 0; font-size: .85rem;
}
.journey-lines dt { color: var(--muted-foreground); }
.journey-lines dd { margin: 0; display: flex; flex-wrap: wrap; gap: 0 8px; }
.journey-note { color: var(--muted-foreground); font-size: .8rem; }
.journey-reach { margin: 0; font-size: .85rem; color: var(--success); }
.journey-reach.bad { color: var(--danger); }
.journey-edit { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: .85rem; }
.journey-field { display: flex; align-items: center; gap: 6px; }
.journey-field input {
  padding: 5px 8px; border: 1px solid var(--border); border-radius: 6px; background: var(--card);
  font: inherit;
}
.journey-field input[type=number] { width: 80px; }
.journey-switch { display: inline-flex; gap: 0; }
.journey-switch .btn:first-child { border-top-right-radius: 0; border-bottom-right-radius: 0; }
.journey-switch .btn:last-child { border-top-left-radius: 0; border-bottom-left-radius: 0; }
</style>
