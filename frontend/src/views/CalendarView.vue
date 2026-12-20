<script setup lang="ts">
// The day types of every person, the household and every car
// (core/day_types): what kind of day each date is and where that came from.
// Pick a date (and a second one for a range) and set or remove a type; past
// dates too, so the history the car habits learn from can be labelled.
// Changes are saved at once and apply from the next plan.
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchCalendar, setDayCar, setDayType } from '../api.js'
import { DAY_TYPE_SOURCES, addDays, isoDate, mondayOf, rangeOf } from '../lib/calendar'

/* eslint-disable @typescript-eslint/no-explicit-any */
const WEEKS = 5
const today = ref(isoDate(new Date()))
const anchor = ref(addDays(mondayOf(today.value), -14))     // grid: the first Monday shown
const data = ref<any | null>(null)
const error = ref('')
const busy = ref(false)

const span = computed(() => ({ start: anchor.value, end: addDays(anchor.value, WEEKS * 7 - 1) }))

const gridWrap = ref<HTMLElement | null>(null)
async function load() {
  try {
    const first = !data.value
    data.value = await fetchCalendar(span.value.start, span.value.end)
    today.value = data.value.today
    error.value = ''
    if (first) {
      // Start with the week before today at the left edge.
      await nextTick()
      const cell = gridWrap.value?.querySelector<HTMLElement>(`th[data-date="${addDays(mondayOf(today.value), -7)}"]`)
      const owner = gridWrap.value?.querySelector<HTMLElement>('th.cal-owner')
      if (cell && owner && gridWrap.value) gridWrap.value.scrollLeft = cell.offsetLeft - owner.offsetWidth - 4
    }
  } catch (e) {
    error.value = String((e as Error).message ?? e)
  }
}
onMounted(load)
watch(span, load)

const owners = computed<any[]>(() => data.value?.owners ?? [])
const dayTypes = computed<any[]>(() => data.value?.day_types ?? [])
const dates = computed<string[]>(() => rangeOf(span.value.start, span.value.end))
const byOwner = computed(() => {
  const out: Record<string, Record<string, any>> = {}
  for (const o of owners.value) out[o.owner] = Object.fromEntries(o.days.map((d: any) => [d.date, d]))
  return out
})

// Selection: an owner and a date range.
const sel = ref<{ owner: string, start: string, end: string } | null>(null)
function pick(owner: string, date: string, extend = false) {
  if (extend && sel.value?.owner === owner) {
    const [a, b] = [sel.value.start, date].sort()
    sel.value = { owner, start: a, end: b }
  } else {
    sel.value = { owner, start: date, end: date }
  }
}
function inSel(owner: string, date: string) {
  return !!sel.value && sel.value.owner === owner && date >= sel.value.start && date <= sel.value.end
}
const selOwner = computed(() => owners.value.find(o => o.owner === sel.value?.owner) ?? null)
const selDays = computed(() => sel.value ? rangeOf(sel.value.start, sel.value.end) : [])
const selHasManual = computed(() => selDays.value.some(d => byOwner.value[sel.value!.owner]?.[d]?.manual))

// One day of a person or the household: where its type came from, and its car.
const selDay = computed(() => sel.value && sel.value.start === sel.value.end
  ? byOwner.value[sel.value.owner]?.[sel.value.start] ?? null : null)
const calName = (e: string) => data.value?.calendars?.[e] ?? e
const cars = computed<any[]>(() => data.value?.cars ?? [])
const carName = (id: string | null) => cars.value.find(c => c.id === id)?.label ?? id ?? ''
const fmtTime = (iso: string | null) => iso ? new Date(iso).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : ''
async function pickCar(car: string) {
  if (!sel.value) return
  busy.value = true
  try {
    await setDayCar(sel.value.owner, sel.value.start, car || null)
    await load()
  } catch (e) {
    error.value = String((e as Error).message ?? e)
  } finally {
    busy.value = false
  }
}

async function apply(type: string | null) {
  if (!sel.value) return
  busy.value = true
  try {
    await setDayType(sel.value.owner, sel.value.start, sel.value.end, type)
    await load()
  } catch (e) {
    error.value = String((e as Error).message ?? e)
  } finally {
    busy.value = false
  }
}

function shift(step: number) {
  sel.value = null
  anchor.value = addDays(anchor.value, step * 7)
}
function toToday() {
  sel.value = null
  anchor.value = addDays(mondayOf(today.value), -14)
}

const fmtDay = (d: string) => new Date(d + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric' })
const fmtLong = (d: string) => new Date(d + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })
const short = (label: string | null) => label ?? ''
function cellTitle(o: any, d: any) {
  if (!d) return ''
  const parts = [fmtLong(d.date)]
  if (d.label) {
    const where = d.calendar ? `${calName(d.calendar.calendar)}: ${d.calendar.title}` : d.detail
    parts.push(`${d.label} (${DAY_TYPE_SOURCES[d.source] ?? d.source}${where ? ': ' + where : ''})`)
  }
  if (d.car) parts.push(`Car: ${carName(d.car)}`)
  if (d.holiday && d.source !== 'holiday') parts.push(`Public holiday: ${d.holiday} (not a working day of ${o.label})`)
  return parts.join('\n')
}
</script>

<template>
  <div class="cal-page">
    <p class="panel-hint cal-intro">
      What kind of day each date is, for each person, the household and each car. A car plans and learns its trips
      by it. Pick a date, or two dates for a range, and set a type; past dates too, so the history is labelled.
      <RouterLink v-if="!owners.some(o => o.kind === 'person')" class="section-link" to="/settings/people">Add people ›</RouterLink>
      <RouterLink class="section-link" to="/settings/calendars">Read from Home Assistant calendars ›</RouterLink>
    </p>

    <div class="cal-toolbar">
      <button class="btn btn-neutral btn-icon" aria-label="Earlier" @click="shift(-1)"><ChevronLeft /></button>
      <button class="btn btn-neutral" @click="toToday">Today</button>
      <button class="btn btn-neutral btn-icon" aria-label="Later" @click="shift(1)"><ChevronRight /></button>
      <span class="cal-span">{{ fmtLong(span.start) }} – {{ fmtLong(span.end) }}</span>
    </div>

    <div class="cal-legend">
      <span v-for="t in dayTypes" :key="t.type" :class="['cal-chip', 'dt-' + t.type]">{{ t.label }}</span>
      <span class="cal-legend-note"><span class="cal-dot" /> entered by hand · <span class="cal-ring" /> from a calendar · lighter: from the working weekdays, holidays or people</span>
    </div>

    <p v-if="error" class="ev-error">{{ error }}</p>

    <!-- One row per owner, one column per day -->
    <div v-if="data" ref="gridWrap" class="panel full cal-grid-wrap" data-testid="calendar-grid">
      <table class="cal-grid">
        <thead>
          <tr>
            <th class="cal-owner" />
            <th v-for="d in dates" :key="d" :data-date="d" :class="{ 'is-today': d === today, 'is-weekend': new Date(d + 'T00:00:00').getDay() % 6 === 0, 'week-start': new Date(d + 'T00:00:00').getDay() === 1 }">
              {{ fmtDay(d) }}
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="o in owners" :key="o.owner" :data-testid="'cal-row-' + o.owner">
            <th class="cal-owner">
              {{ o.label }}
              <span v-if="o.kind === 'car' && o.people?.length" class="cal-owner-sub">{{ o.people.join(', ') }}</span>
              <span v-else-if="o.kind === 'person' && o.holiday_country" class="cal-owner-sub">{{ o.holiday_country }}{{ o.holiday_region ? '-' + o.holiday_region : '' }}</span>
            </th>
            <td v-for="d in dates" :key="d"
                :class="['cal-cell', byOwner[o.owner]?.[d]?.type ? 'dt-' + byOwner[o.owner][d].type : '',
                         { 'is-manual': byOwner[o.owner]?.[d]?.manual, 'is-sel': inSel(o.owner, d),
                           'is-today': d === today, 'is-past': d < today, 'week-start': new Date(d + 'T00:00:00').getDay() === 1 }]"
                :title="cellTitle(o, byOwner[o.owner]?.[d])"
                :data-testid="'cal-' + o.owner + '-' + d"
                @click="pick(o.owner, d, $event.shiftKey || (!!sel && sel.owner === o.owner && sel.start === sel.end && sel.start !== d))">
              <span class="cal-cell-label">{{ short(byOwner[o.owner]?.[d]?.label) }}</span>
              <span v-if="byOwner[o.owner]?.[d]?.manual" class="cal-dot" />
              <span v-else-if="byOwner[o.owner]?.[d]?.calendar" class="cal-ring" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- The selection: set or remove a type -->
    <div v-if="sel && selOwner" class="panel full cal-editor" data-testid="calendar-editor">
      <div class="cal-editor-title">
        <b>{{ selOwner.label }}</b>:
        {{ fmtLong(sel.start) }}<template v-if="sel.end !== sel.start"> – {{ fmtLong(sel.end) }} ({{ selDays.length }} days)</template>
        <span class="cal-editor-hint">· click another date (or shift-click) for a range</span>
      </div>
      <div v-if="selDay && selOwner.kind !== 'car'" class="cal-source" data-testid="calendar-source">
        <div>
          <span class="cal-source-k">From</span>
          <template v-if="selDay.calendar">
            {{ calName(selDay.calendar.calendar) }}: <b>{{ selDay.calendar.title }}</b>
            <template v-if="selDay.calendar.start"> at {{ fmtTime(selDay.calendar.start) }}</template>
            <span class="cal-source-rule">(rule {{ selDay.calendar.rule + 1 }})</span>
          </template>
          <template v-else-if="selDay.source">{{ DAY_TYPE_SOURCES[selDay.source] ?? selDay.source }}<template v-if="selDay.detail">: {{ selDay.detail }}</template></template>
          <template v-else>nothing: no type on this day</template>
        </div>
        <div v-if="selDay.also?.length" class="cal-source-also">
          Also matched:
          <span v-for="m in selDay.also" :key="m.rule + m.title">{{ m.label }} from “{{ m.title }}” (rule {{ m.rule + 1 }})</span>
        </div>
        <div v-if="selDay.calendar && selDay.manual" class="cal-source-also">The entry by hand wins over the calendar.</div>
        <label v-if="cars.length && selDay.type" class="cal-car">
          <span class="cal-source-k">Car</span>
          <select :value="selDay.car_picked ?? ''" :disabled="busy" data-testid="day-car" @change="pickCar(($event.target as HTMLSelectElement).value)">
            <option value="">{{ selDay.calendar?.car ? `As the calendar says (${carName(selDay.calendar.car)})` : 'Their usual cars' }}</option>
            <option v-for="c in cars" :key="c.id" :value="c.id">{{ c.label }}</option>
          </select>
        </label>
      </div>
      <div class="cal-editor-actions">
        <button v-for="t in dayTypes" :key="t.type" type="button" :disabled="busy"
                :class="['btn', 'cal-type-btn', 'dt-' + t.type]" :data-testid="'set-' + t.type"
                @click="apply(t.type)">{{ t.label }}</button>
        <button type="button" class="btn btn-neutral" :disabled="busy || !selHasManual" data-testid="remove-day-type"
                @click="apply(null)">Remove entry</button>
        <button type="button" class="btn btn-neutral" @click="sel = null">Close</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cal-intro { margin: 0 0 12px; }
.cal-toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:6px; margin-bottom:10px; }
.cal-toolbar :deep(svg) { width:16px; height:16px; }
.cal-span { font-weight:600; margin-left:6px; }
.cal-legend { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-bottom:12px; font-size:.78rem; }
.cal-legend-note { color:var(--muted-foreground); display:inline-flex; align-items:center; gap:4px; }
.cal-chip { padding:2px 8px; border-radius:999px; }
.cal-grid-wrap { overflow-x:auto; padding:0 8px 8px 0; }
.cal-grid { border-collapse:separate; border-spacing:2px; font-size:.72rem; }
.cal-grid th { font-weight:500; color:var(--muted-foreground); white-space:nowrap; padding:2px 4px; }
.cal-grid th.is-today { color:var(--primary); font-weight:700; }
.cal-grid th.is-weekend { opacity:.7; }
.cal-owner { position:sticky; left:0; background:var(--card); text-align:left; min-width:8rem; z-index:1; padding:4px 8px !important; box-shadow:2px 0 0 var(--card); }
.cal-owner-sub { display:block; font-size:.66rem; color:var(--muted-foreground); font-weight:400; }
.cal-cell { position:relative; min-width:3.6rem; height:2.4rem; border-radius:6px; background:var(--muted); cursor:pointer; text-align:center; vertical-align:middle; padding:0 2px; }
.cal-cell.week-start, .cal-grid th.week-start { border-left:2px solid var(--border); }
.cal-cell-label { display:block; font-size:.64rem; line-height:1.1; overflow:hidden; text-overflow:ellipsis; }
.cal-cell.is-past { filter:saturate(.6); }
.cal-cell.is-today { outline:2px solid var(--primary); outline-offset:-2px; }
.cal-cell.is-sel { outline:3px solid var(--foreground); outline-offset:-3px; }
.cal-dot { position:absolute; top:3px; right:3px; width:6px; height:6px; border-radius:50%; background:currentColor; display:inline-block; }
.cal-legend-note .cal-dot { position:static; }
.cal-ring { position:absolute; top:3px; right:3px; width:7px; height:7px; border-radius:50%; border:1.5px solid currentColor; display:inline-block; }
.cal-legend-note .cal-ring { position:static; }
/* Day types: a light tint where inferred, the full colour where entered by hand. */
.dt-working_away { background:color-mix(in oklab, #64748b 18%, transparent); color:#334155; }
.dt-home_office { background:color-mix(in oklab, #2563eb 18%, transparent); color:#1d4ed8; }
.dt-day_off { background:color-mix(in oklab, #16a34a 18%, transparent); color:#15803d; }
.dt-public_holiday { background:color-mix(in oklab, #dc2626 18%, transparent); color:#b91c1c; }
.dt-away { background:color-mix(in oklab, #d97706 20%, transparent); color:#b45309; }
.dt-journey { background:color-mix(in oklab, #9333ea 18%, transparent); color:#7e22ce; }
.is-manual.dt-working_away { background:color-mix(in oklab, #64748b 38%, transparent); }
.is-manual.dt-home_office { background:color-mix(in oklab, #2563eb 38%, transparent); }
.is-manual.dt-day_off { background:color-mix(in oklab, #16a34a 38%, transparent); }
.is-manual.dt-public_holiday { background:color-mix(in oklab, #dc2626 38%, transparent); }
.is-manual.dt-away { background:color-mix(in oklab, #d97706 40%, transparent); }
.is-manual.dt-journey { background:color-mix(in oklab, #9333ea 38%, transparent); }
:global(.dark) .dt-working_away, :global(.dark) .dt-home_office, :global(.dark) .dt-day_off,
:global(.dark) .dt-public_holiday, :global(.dark) .dt-away, :global(.dark) .dt-journey { color:var(--foreground); }
.cal-editor { position:sticky; bottom:8px; z-index:2; }
.cal-editor-title { margin-bottom:8px; }
.cal-editor-hint { color:var(--muted-foreground); font-size:.8rem; }
.cal-editor-actions { display:flex; flex-wrap:wrap; gap:6px; }
.cal-type-btn { border:1px solid transparent; }
.cal-source { display:grid; gap:4px; font-size:.84rem; margin-bottom:10px; }
.cal-source-k { color:var(--muted-foreground); margin-right:6px; }
.cal-source-rule { color:var(--muted-foreground); font-size:.78rem; margin-left:4px; }
.cal-source-also { color:var(--muted-foreground); font-size:.8rem; display:flex; flex-wrap:wrap; gap:4px 10px; }
.cal-car { display:flex; align-items:center; gap:4px; }
</style>
