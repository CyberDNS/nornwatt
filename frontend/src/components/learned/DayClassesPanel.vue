<script setup lang="ts">
// Whether a learned consumption forecast uses the household's day classes
// (someone home all day, away), and the held-out error with and without them.
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import InfoHint from '../InfoHint.vue'
import { dayClassRows, dayTypesHeadline } from '../../lib/dayClasses'
import { fmt } from '../../lib/format'
import type { DayTypesView } from '../../lib/learned/types'

const props = defineProps<{ view: DayTypesView }>()
const rows = computed(() => dayClassRows(props.view))
const headline = computed(() => dayTypesHeadline(props.view))
const pct = computed(() => Math.round((props.view?.min_gain_share ?? 0.1) * 100))
</script>

<template>
  <div class="subpanel" data-testid="day-types">
    <h3>{{ $t('learning.dayTypes.panel.title') }} <InfoHint v-if="!view?.configured">
      <i18n-t keypath="learning.dayTypes.panel.notConfigured" scope="global">
        <template #calendar><RouterLink to="/calendar">{{ $t('learning.dayTypes.panel.calendar') }}</RouterLink></template>
      </i18n-t>
    </InfoHint><InfoHint v-else-if="rows.length">
      {{ $t('learning.dayTypes.panel.footnote', { pct, gain: fmt(view.min_gain_kwh, 2), days: view.min_days ?? '' }) }}
    </InfoHint></h3>
    <p class="day-types-headline">{{ headline }}</p>
    <template v-if="view?.configured && rows.length">
      <div class="table-scroll"><table>
        <thead>
          <tr>
            <th>{{ $t('learning.dayTypes.panel.dayClass') }}</th><th>{{ $t('learning.dayTypes.panel.days') }}</th>
            <th>{{ $t('learning.dayTypes.panel.errorWithout') }}</th><th>{{ $t('learning.dayTypes.panel.errorWith') }}</th>
            <th>{{ $t('learning.dayTypes.panel.result') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.cls" :class="{ 'day-types-used': r.used }">
            <td>{{ r.label }}</td>
            <td>{{ r.days }}</td>
            <td>{{ r.maeWithout != null ? $t('learning.kwhPerDay', { value: fmt(r.maeWithout, 2) }) : fmt(r.maeWithout, 2) }}</td>
            <td>{{ r.maeWith != null ? $t('learning.kwhPerDay', { value: fmt(r.maeWith, 2) }) : fmt(r.maeWith, 2) }}</td>
            <td>{{ r.result }}</td>
          </tr>
        </tbody>
      </table></div>
    </template>
  </div>
</template>

<style scoped>
.day-types-headline { margin: 0 0 8px; }
.day-types-used td:first-child { font-weight: 600; }
</style>
