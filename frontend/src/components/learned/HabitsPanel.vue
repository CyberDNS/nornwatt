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
      <div class="k">Days learned</div>
      <div class="v">{{ model?.days ?? 0 }}</div>
      <div class="savings-sub">
        {{ model?.confident ? 'enough to plan with' : `${item.min_days} needed to plan with` }}<template
          v-if="model?.outliers"> · {{ model.outliers }} long {{ model.outliers === 1 ? 'trip' : 'trips' }} left out</template></div>
    </div>
    <div class="card">
      <div class="k">Predictable to</div>
      <div class="v">{{ model?.mae_kwh == null ? '—' : '± ' + fmt(model.mae_kwh, 1) + ' kWh' }}</div>
      <div class="savings-sub">per day, against the other days of its weekday</div>
    </div>
    <div class="card" v-if="item.plug_examples?.length">
      <div class="k">Plugged in at night</div>
      <div class="savings-sub" style="margin-top:4px">on a workday, coming home with</div>
      <div v-for="e in item.plug_examples" :key="e.soc_pct" style="white-space:nowrap">
        {{ e.soc_pct }} % → <b>{{ fmtShare(e.probability) }}</b>
      </div>
      <div class="savings-sub" v-if="!model?.plug_slope">not enough evenings yet to tell by the charge level</div>
    </div>
    <div class="card" v-if="model?.kwh_per_km != null">
      <div class="k">Energy per 100 {{ distanceUnit() }}</div>
      <div class="v">{{ fmt(toShown('consumption', model.kwh_per_km * 100), 1) }} kWh</div>
      <div class="savings-sub">from the SoC and the odometer<template
        v-if="model.odometer_days"> · {{ model.odometer_days }} {{ model.odometer_days === 1 ? 'day' : 'days' }} from the odometer alone</template></div>
    </div>
  </div>

  <div class="subpanel">
    <h3>By weekday</h3>
    <div class="table-scroll"><table data-testid="habits-weekdays">
      <thead><tr>
        <th>Day</th><th>Typical</th><th>Busier (P80)</th><th>P95</th>
        <th>Leaves</th><th>Back</th><th>Plugged in at night</th>
      </tr></thead>
      <tbody>
        <tr v-for="r in habitRows" :key="r.name">
          <td>{{ r.name }}<span v-if="r.pooled" title="Too few days of its own: learned from all days of its kind">*</span></td>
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
      Energy the car's battery used per day. * Too few days of its own yet: learned from all
      weekdays (Monday to Friday) or the weekend. Leaves and back are the typical (median) times, shown
      when the car was seen leaving on at least half of those days, or on three of them while it drives on most.
      <template v-if="weekdayBorrowed">
        Times and shares marked ↑
        are borrowed: too few of these days showed them while the car drives on most of them, so they
        come from all days Monday to Friday, or the weekend (hover for where from).
      </template>
    </div>
  </div>

  <div v-if="dayTypeRows.length" class="subpanel">
    <h3>By day type</h3>
    <div class="table-scroll"><table data-testid="habits-day-types">
      <thead><tr>
        <th>Day type</th><th>Weekday</th><th>Days</th><th>Typical</th><th>Busier (P80)</th>
        <th>Leaves</th><th>Back</th><th>Plugged in at night</th>
      </tr></thead>
      <tbody>
        <tr v-for="r in dayTypeRows" :key="r.key">
          <td>{{ r.type }}</td>
          <td>{{ r.weekday }}</td>
          <td>{{ r.days ?? '—' }}<span v-if="r.few_days" style="color:var(--muted-foreground);cursor:help"
              title="Few days of this type: learned from them with a wide energy spread"> few</span></td>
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
      Learned from the days of each type (Calendar). A day uses its type on its weekday when that
      has at least three days, else its type over all weekdays, else the weekday model above;
      a public holiday or day off without learned days has no trip. A type with only two days
      ("few") is learned from them with a wide spread: its busiest day as P80. Days away or on a
      journey are not learned from.
      <template v-if="typeBorrowed">
        Times and shares marked ↑
        are borrowed: the car drives on most of these days but too few of them showed the time, so
        it comes from the next wider level (the type over all weekdays, the weekday, all days of its
        kind; hover for which).
      </template>
    </div>
  </div>

  <div class="subpanel">
    <h3>Energy used per day</h3>
    <PlotlyChart v-if="habitTraces.length" :traces="habitTraces" :layout="HABIT_LAYOUT()" height="300px" />
    <p v-else class="panel-hint">No complete day of the car's SoC yet.</p>
  </div>

  <p class="section-note" data-testid="habits-plan-note">
    <template v-if="item.use_in_plan">
      <b>In the plan:</b> the plan follows the car over the next days, as far as it looks (at most
      {{ item.settings.lookahead_days }} days after the next target's day): every target of the week, and on
      each weekday with a usual departure and arrival a trip that uses the energy of {{ quantileText }}.
      The car charges where that is cheapest over all of them, also ahead of a target or for a day without
      one, and so that it comes home with {{ fmt(item.settings.reserve_soc_pct, 0) }} % left. The targets
      stay as you set them. While the car is away, the plan counts on it being plugged in at its usual
      arrival when that is at least {{ fmt(item.settings.plug_in_threshold_pct, 0) }} % likely, from the
      charge level it is expected to come home with.
      <template v-if="!model?.confident">It starts once {{ item.min_days }} days are learned.</template>
    </template>
    <template v-else>
      <b>Not used by the plan.</b> Turn on <i>Plan with the learned driving habits</i> in the
      <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: item.device_id } }">car's settings ›</RouterLink>
      to plan every target of the week and the trips in between together.
    </template>
  </p>
</template>
