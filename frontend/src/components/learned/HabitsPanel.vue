<script setup lang="ts">
// A car's driving habits: energy per day, when it leaves and comes back and
// how often it is plugged in at night, per weekday and per day type.
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import PlotlyChart from '../PlotlyChart'
import BorrowedValue from './BorrowedValue.vue'
import { distanceUnit, fmt, fmtPct, toShown } from '../../lib/format'
import { fitColours } from '../../lib/learned/colours'
import {
  anyBorrowed, dayTypeRows as buildDayTypeRows, HABIT_LAYOUT, habitTraces as buildHabitTraces,
  quantileText as needText, weekdayRows,
} from '../../lib/learned/habits'
import type { Habit, LearnedHabits } from '../../lib/learned/types'

const props = defineProps<{ item: LearnedHabits }>()

const model = computed(() => props.item.model ?? null)
const habitRows = computed(() => weekdayRows(model.value))
const dayTypeRows = computed(() => buildDayTypeRows(model.value, props.item.days ?? []))
/** A share as a whole percentage. */
const fmtShare = (v: number | null | undefined) => fmtPct(v, 0)
// Where a habit's value came from when it had none of its own.
const from = (r: Habit, name: string) => r.origin?.[name] ?? null
const weekdayBorrowed = computed(() => anyBorrowed(habitRows.value))
const typeBorrowed = computed(() => anyBorrowed(dayTypeRows.value))
const quantileText = computed(() => needText(props.item.settings?.need_quantile))
const habitTraces = computed(() => buildHabitTraces(props.item.days ?? [], fitColours()))
</script>

<template>
  <div class="kpis">
    <div class="card">
      <div class="k">{{ $t('learning.habits.panel.daysLearned') }}</div>
      <div class="v">{{ model?.days ?? 0 }}</div>
      <div class="savings-sub">
        {{ model?.confident ? $t('learning.habits.panel.enough') : $t('learning.habits.panel.needed', { n: item.min_days }) }}<template
          v-if="model?.outliers"> · {{ $t('learning.habits.panel.longTrips', { n: model.outliers }, model.outliers) }}</template></div>
    </div>
    <div class="card">
      <div class="k">{{ $t('learning.habits.panel.predictable') }}</div>
      <div class="v">{{ model?.mae_kwh == null ? '—' : '± ' + fmt(model.mae_kwh, 1) + ' kWh' }}</div>
      <div class="savings-sub">{{ $t('learning.habits.panel.predictableSub') }}</div>
    </div>
    <div class="card" v-if="item.plug_examples?.length">
      <div class="k">{{ $t('learning.habits.panel.pluggedIn') }}</div>
      <div class="savings-sub" style="margin-top:4px">{{ $t('learning.habits.panel.comingHome') }}</div>
      <div v-for="e in item.plug_examples" :key="e.soc_pct" style="white-space:nowrap">
        {{ e.soc_pct }} % → <b>{{ fmtShare(e.probability) }}</b>
      </div>
      <div class="savings-sub" v-if="!model?.plug_slope">{{ $t('learning.habits.panel.fewEvenings') }}</div>
    </div>
    <div class="card" v-if="model?.kwh_per_km != null">
      <div class="k">{{ $t('learning.habits.panel.energyPer100', { unit: distanceUnit() }) }}</div>
      <div class="v">{{ fmt(toShown('consumption', model.kwh_per_km * 100), 1) }} kWh</div>
      <div class="savings-sub">{{ $t('learning.habits.panel.fromSocOdometer') }}<template
        v-if="model.odometer_days"> · {{ $t('learning.habits.panel.odometerDays', { n: model.odometer_days }, model.odometer_days) }}</template></div>
    </div>
  </div>

  <div class="subpanel">
    <h3>{{ $t('learning.habits.panel.byWeekday') }}</h3>
    <div class="table-scroll"><table data-testid="habits-weekdays">
      <thead><tr>
        <th>{{ $t('learning.forecast.day') }}</th><th>{{ $t('learning.habits.panel.typical') }}</th><th>{{ $t('learning.habits.panel.busier') }}</th><th>{{ $t('learning.habits.panel.p95') }}</th>
        <th>{{ $t('learning.habits.panel.leaves') }}</th><th>{{ $t('learning.habits.panel.back') }}</th><th>{{ $t('learning.habits.panel.pluggedIn') }}</th>
      </tr></thead>
      <tbody>
        <tr v-for="r in habitRows" :key="r.name">
          <td>{{ r.name }}<span v-if="r.pooled" :title="$t('learning.habits.panel.pooled')">*</span></td>
          <td>{{ fmt(r.p50_kwh, 1) }} kWh</td>
          <td>{{ fmt(r.p80_kwh, 1) }} kWh</td>
          <td>{{ fmt(r.p95_kwh, 1) }} kWh</td>
          <td><BorrowedValue :text="r.departure ?? '—'" :from="from(r, 'departure')" :weekday="r.wd" /></td>
          <td><BorrowedValue :text="r.arrival ?? '—'" :from="from(r, 'arrival')" :weekday="r.wd" /></td>
          <td><BorrowedValue :text="fmtShare(r.plug_in_share)" :from="from(r, 'plug_in_share')" :weekday="r.wd" /></td>
        </tr>
      </tbody>
    </table></div>
    <div class="footnote">
      {{ $t('learning.habits.panel.weekdayFootnote') }}
      <template v-if="weekdayBorrowed">{{ $t('learning.habits.panel.weekdayBorrowed') }}</template>
    </div>
  </div>

  <div v-if="dayTypeRows.length" class="subpanel">
    <h3>{{ $t('learning.habits.panel.byDayType') }}</h3>
    <div class="table-scroll"><table data-testid="habits-day-types">
      <thead><tr>
        <th>{{ $t('learning.habits.panel.dayType') }}</th><th>{{ $t('learning.habits.panel.weekday') }}</th><th>{{ $t('learning.dayTypes.panel.days') }}</th>
        <th>{{ $t('learning.habits.panel.typical') }}</th><th>{{ $t('learning.habits.panel.busier') }}</th>
        <th>{{ $t('learning.habits.panel.leaves') }}</th><th>{{ $t('learning.habits.panel.back') }}</th><th>{{ $t('learning.habits.panel.pluggedIn') }}</th>
      </tr></thead>
      <tbody>
        <tr v-for="r in dayTypeRows" :key="r.key">
          <td>{{ r.type }}</td>
          <td>{{ r.weekday }}</td>
          <td>{{ r.days ?? '—' }} <span v-if="r.few_days" style="color:var(--muted-foreground);cursor:help"
              :title="$t('learning.habits.panel.fewTitle')">{{ $t('learning.habits.panel.few') }}</span></td>
          <template v-if="r.note"><td colspan="5" style="color:var(--muted-foreground)">{{ r.note }}</td></template>
          <template v-else>
            <td>{{ fmt(r.p50_kwh, 1) }} kWh</td>
            <td>{{ fmt(r.p80_kwh, 1) }} kWh</td>
            <td><BorrowedValue :text="r.departure ?? '—'" :from="from(r, 'departure')" :weekday="r.wd" /></td>
            <td><BorrowedValue :text="r.arrival ?? '—'" :from="from(r, 'arrival')" :weekday="r.wd" /></td>
            <td><BorrowedValue :text="fmtShare(r.plug_in_share)" :from="from(r, 'plug_in_share')" :weekday="r.wd" /></td>
          </template>
        </tr>
      </tbody>
    </table></div>
    <div class="footnote">
      {{ $t('learning.habits.panel.typeFootnote') }}
      <template v-if="typeBorrowed">{{ $t('learning.habits.panel.typeBorrowed') }}</template>
    </div>
  </div>

  <div class="subpanel">
    <h3>{{ $t('learning.habits.panel.energyTitle') }}</h3>
    <PlotlyChart v-if="habitTraces.length" :traces="habitTraces" :layout="HABIT_LAYOUT()" height="300px" />
    <p v-else class="panel-hint">{{ $t('learning.habits.panel.noDay') }}</p>
  </div>

  <p class="section-note" data-testid="habits-plan-note">
    <i18n-t v-if="item.use_in_plan" :keypath="model?.confident ? 'learning.habits.planNote.inUse' : 'learning.habits.planNote.inUseStarting'" scope="global">
      <template #inPlan><b>{{ $t('learning.planNote.inPlan') }}</b></template>
      <template #days>{{ item.settings.lookahead_days }}</template>
      <template #quantile>{{ quantileText }}</template>
      <template #reserve>{{ fmt(item.settings.reserve_soc_pct, 0) }}</template>
      <template #threshold>{{ fmt(item.settings.plug_in_threshold_pct, 0) }}</template>
      <template #needed>{{ item.min_days }}</template>
    </i18n-t>
    <i18n-t v-else keypath="learning.habits.planNote.notUsed" scope="global">
      <template #notUsed><b>{{ $t('learning.planNote.notUsed') }}</b></template>
      <template #setting><i>{{ $t('learning.habits.planNote.setting') }}</i></template>
      <template #link>
        <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: item.device_id } }">{{ $t('learning.planNote.carSettings') }}</RouterLink>
      </template>
    </i18n-t>
  </p>
</template>
