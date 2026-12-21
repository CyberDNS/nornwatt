<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import type { LearnedEntry, LearnedItem, LearnedPrice } from '../api'
import type { AccuracyData } from '../lib/forecastAccuracy'
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchForecastAccuracy, fetchLearned, readableError } from '../api'
import ForecastAccuracy from '../components/learned/ForecastAccuracy.vue'
import RangeButtons from '../components/RangeButtons.vue'
import { labelOf } from '../stores/status'
import { deviceLink, learnedDeviceId } from '../lib/deviceLinks'
import { leadLabel, METRICS, pickLead } from '../lib/forecastAccuracy'
import { LEARNED_KINDS, learnedHeadline, learnedStatus, learnedTitle } from '../lib/learned'
import { isDeviceModel } from '../lib/learned/types'
import { usedClassLabels, usesDayTypes } from '../lib/dayClasses'
import { PURPOSE_ORDER, PURPOSE_TITLES, purposeOf } from '../lib/purposes'
import { vehicles } from '../stores/inventory'
import { injectStatus } from '../composables/useStatus'

// The past, turned into knowledge.  First how well the forecasts the plan
// works with turned out: prices, solar and the consumption Nornwatt does not
// control, each against what happened, for a forecast made some days ahead.
// Below, collapsed, every model Nornwatt has learned from what it measured,
// by what the devices are for: whether planning uses it and how accurate it
// is; the charts of a model are on its device's page.
const items = ref<LearnedEntry[]>([])
const loading = ref(true)
const error = ref('')

onMounted(async () => {
  try {
    items.value = await fetchLearned({ summary: true })
  } catch (e) {
    error.value = readableError(e)
  } finally {
    loading.value = false
  }
})

// ── forecast against reality ──
const RANGES = [{ label: '7 days', days: 7 }, { label: '14 days', days: 14 }, { label: '30 days', days: 30 }] as const
const range = ref<(typeof RANGES)[number]>(RANGES[0])
const accuracy = ref<AccuracyData | null>(null)
const accuracyError = ref('')
async function loadAccuracy() {
  try {
    accuracy.value = await fetchForecastAccuracy(range.value.days)
    accuracyError.value = ''
  } catch (e) {
    accuracyError.value = readableError(e)
  }
}
onMounted(loadAccuracy)
watch(range, loadAccuracy)

// Which forecast: made the same day, 1 day ahead, … (one choice for all three).
const wanted = ref<number | null>(1)
const leads = computed(() => accuracy.value?.leads ?? [])
const lead = computed(() => pickLead(leads.value, wanted.value))
const leadOptions = computed(() => leads.value.map(l => ({ label: leadLabel(l), lead: l })))
const activeLead = computed(() => leadOptions.value.find(o => o.lead === lead.value) ?? null)

const status = injectStatus()
/** What the device of a model is for; a model without a known device counts as an appliance. */
function purpose(item: LearnedItem): string {
  if (item.kind === 'habits' || (item.kind === 'power_curve' && item.device_kind === 'vehicle')) return 'mobility'
  const id = learnedDeviceId(item)
  const device = (status.value?.devices ?? []).find(d => d.device_id === id)
  return device ? purposeOf(device) : 'appliance'
}
const ABOUT: Record<string, string> = {
  generation: 'The PV system learned from its measured production against past weather forecasts: orientation, tilt, peak power, shading and snow. Feeds the solar forecast.',
  mobility: 'How much energy each car uses per weekday, when it leaves and comes back and how often it is plugged in at night. With it the plan follows each car over the next days: every target of the week and the trips in between. And how the charging power drops as each car fills up, so a top-off takes as long as it really does.',
  storage: 'Efficiency and constant self-consumption of each battery, from the energy charged and discharged against the change of the stored energy. Tells the planner what shifting and holding energy really costs. And how much power each battery takes and gives at each SoC: most slow down when nearly full.',
  heating_cooling: 'How much heating and cooling consume per day, from the outdoor temperature and the kind of day; for a heat pump that runs and pauses, its on/off cycle, so the next hours follow whether it runs now; and for the loads Nornwatt runs, how fast their value drifts while idle and moves while running.',
  appliance: 'Daily energy per consumer from the kind of day, spread over the day with a learned hourly shape; for a device that runs and pauses, such as a freezer, its on/off cycle for the next hours. Feeds the consumption forecast.',
}
// A price forecast belongs to no device: it has a group and a page of its own.
const priceItems = computed(() => items.value.filter((i): i is LearnedPrice => i.kind === 'price'))
const deviceItems = computed(() => items.value.filter(isDeviceModel))
const PRICE_KIND = LEARNED_KINDS.find(k => k.id === 'price')!
const groups = computed(() => PURPOSE_ORDER
  .map(p => ({ id: p, title: PURPOSE_TITLES[p], about: ABOUT[p] ?? '', items: deviceItems.value.filter(i => purpose(i) === p) }))
  .filter(g => g.items.length))

const counts = computed(() => {
  const ok = items.value.filter(i => learnedStatus(i).cls === 'pill-ok').length
  return { ok, total: items.value.length }
})

function link(item: LearnedItem): string {
  const id = learnedDeviceId(item)
  const isCar = vehicles.value.some(v => v.vehicle_id === id)
  return deviceLink({ device_id: id, category: isCar ? 'vehicle' : null }) + '#learned'
}
/** The day types of a model that has them (a consumption forecast). */
const dayTypes = (item: LearnedItem) => ('day_types' in item ? item.day_types : null)
const name = (item: LearnedItem) => item.label ?? labelOf(learnedDeviceId(item))
</script>

<template>
  <div>
    <div class="learn-toolbar" data-testid="accuracy-toolbar">
      <div v-if="leadOptions.length" class="learn-toolbar-group">
        <span class="learn-toolbar-label">Forecast made</span>
        <RangeButtons :ranges="leadOptions" :active="activeLead" aria-label="Forecast made" data-testid="lead-switch"
                      @pick="(o: { lead: number }) => (wanted = o.lead)" />
      </div>
      <RangeButtons :ranges="RANGES" :active="range" class="learn-toolbar-range" aria-label="Days shown" data-testid="accuracy-range"
                    @pick="(r: typeof range) => (range = r)" />
    </div>
    <div v-if="accuracyError" class="panel ev-error">Could not load the forecasts: {{ accuracyError }}</div>
    <ForecastAccuracy
      v-for="m in METRICS" :key="m" :metric="m" :data="accuracy" :lead="lead"
    />
    <p class="panel-hint learn-footnote">
      Same day: the forecast the day started with, at midnight. 1 day ahead: the forecast made a day earlier,
      before that day's prices were published; and so on, as far as the plan looks ahead. Each compares what the
      plan worked with, whatever made the forecast. A day without a recorded forecast stays empty.
    </p>

    <div v-if="loading" class="text-muted-foreground py-4 text-sm">Loading…</div>
    <div v-else-if="error" class="panel ev-error">Could not load the learned models: {{ error }}</div>
    <div v-else-if="!items.length" class="panel empty-state">
      <h2>Nothing is learned yet</h2>
      <p>
        Give a consumer a learned forecast, or add a battery or a load kept between two thresholds
        (aquarium cooler, AC, …), and what Nornwatt learns about it appears here.
      </p>
      <RouterLink class="btn btn-primary" to="/settings/devices">Open device settings</RouterLink>
    </div>

    <details v-else class="panel full learn-models" data-testid="learned-models">
      <summary>
        <h2>Learned models</h2>
        <span class="link-row-sub">{{ counts.ok }} of {{ counts.total }} in use by the planner</span>
      </summary>
      <p class="panel-hint" style="margin:0 0 14px">
        Learned from what was measured: {{ counts.ok }} of {{ counts.total }} models are in use by the planner.
        Open a device for the charts: what was learned under Past, the forecast it gives under Future.
        <template v-if="priceItems.length">The price forecast has a page of its own.</template>
      </p>
      <div v-if="priceItems.length" class="learn-group" data-testid="learned-price">
        <h3>{{ PRICE_KIND.title }}</h3>
        <p class="panel-hint">{{ PRICE_KIND.about }}</p>
        <div class="link-list">
          <RouterLink v-for="i in priceItems" :key="i.id" :to="'/learning/prices/' + encodeURIComponent(i.id)" class="link-row">
            <span class="link-row-main">{{ i.zone }} <span class="link-row-sub">· {{ learnedTitle(i) }}</span></span>
            <span class="link-row-sub hidden sm:inline">{{ learnedHeadline(i) }}</span>
            <span :class="['pill', learnedStatus(i).cls]">{{ learnedStatus(i).text }}</span>
            <ChevronRight class="link-row-chevron" />
          </RouterLink>
        </div>
      </div>
      <div v-for="g in groups" :key="g.id" class="learn-group" :data-testid="'learned-' + g.id">
        <h3>{{ g.title }}</h3>
        <p class="panel-hint">{{ g.about }}</p>
        <div class="link-list">
          <RouterLink v-for="i in g.items" :key="i.id" :to="link(i)" class="link-row">
            <span class="link-row-main">{{ name(i) }} <span class="link-row-sub">· {{ learnedTitle(i) }}</span></span>
            <span class="link-row-sub hidden sm:inline">{{ learnedHeadline(i) }}</span>
            <span v-if="usesDayTypes({ day_types: dayTypes(i) })" class="pill pill-day-types" data-testid="day-types-badge"
                  :title="'Uses day types: ' + usedClassLabels(dayTypes(i)).join(', ')">Day types</span>
            <span :class="['pill', learnedStatus(i).cls]">{{ learnedStatus(i).text }}</span>
            <ChevronRight class="link-row-chevron" />
          </RouterLink>
        </div>
      </div>
    </details>
  </div>
</template>

<style scoped>
.learn-toolbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px 16px; margin-bottom:12px; }
.learn-toolbar-group { display:flex; flex-wrap:wrap; align-items:center; gap:4px 10px; min-width:0; }
.learn-toolbar-label { font-size:.82rem; color:var(--muted-foreground); }
.learn-toolbar :deep(.range-btns) { margin-bottom:0; }
.learn-footnote { margin:-4px 0 16px; }
.learn-models > summary { display:flex; align-items:baseline; gap:10px; flex-wrap:wrap; cursor:pointer; list-style:revert; }
.learn-models > summary h2 { display:inline; margin:0; }
.learn-models[open] > summary { margin-bottom:12px; }
.learn-group + .learn-group { margin-top:18px; }
.learn-group h3 { margin:0 0 4px; }
</style>
