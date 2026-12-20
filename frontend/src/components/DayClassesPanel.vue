<script setup lang="ts">
// Whether a learned consumption forecast uses the household's day classes
// (someone home all day, away), and the held-out error with and without them.
/* eslint-disable @typescript-eslint/no-explicit-any */
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { dayClassRows, dayTypesHeadline } from '../lib/dayClasses'

const props = defineProps<{ view: any }>()
const rows = computed(() => dayClassRows(props.view))
const headline = computed(() => dayTypesHeadline(props.view))
const fmt = (v: number | null | undefined) => (v == null ? '—' : v.toFixed(2))
const pct = computed(() => Math.round((props.view?.min_gain_share ?? 0.1) * 100))
</script>

<template>
  <div class="subpanel" data-testid="day-types">
    <h3>Day types</h3>
    <p class="day-types-headline">{{ headline }}</p>
    <p v-if="!view?.configured" class="footnote">
      Add the people of the household or mark days in the <RouterLink to="/calendar">calendar</RouterLink>,
      and this forecast tries whether days when someone is home all day, or the household is away, need a
      forecast of their own.
    </p>
    <template v-else-if="rows.length">
      <table>
        <thead>
          <tr><th>Day class</th><th>Days</th><th>Error without</th><th>Error with</th><th>Result</th></tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.cls" :class="{ 'day-types-used': r.used }">
            <td>{{ r.label }}</td>
            <td>{{ r.days }}</td>
            <td>{{ fmt(r.maeWithout) }}<template v-if="r.maeWithout != null"> kWh/day</template></td>
            <td>{{ fmt(r.maeWith) }}<template v-if="r.maeWith != null"> kWh/day</template></td>
            <td>{{ r.result }}</td>
          </tr>
        </tbody>
      </table>
      <div class="footnote">
        Errors are the mean daily-energy error on held-out days: each day is forecast by a model fitted
        without it. A day class is used when its error falls by at least {{ pct }} % and
        {{ fmt(view.min_gain_kwh) }} kWh/day without making regular days worse, and needs at least
        {{ view.min_days }} days of history. Days of a class not used count as regular days.
      </div>
    </template>
  </div>
</template>

<style scoped>
.day-types-headline { margin: 0 0 8px; }
.day-types-used td:first-child { font-weight: 600; }
</style>
