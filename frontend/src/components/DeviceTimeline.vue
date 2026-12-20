<script setup lang="ts">
import type { GroupTimeline, Lane, Part, TimelineData, TimelineView } from '../lib/timeline/types'
import type { Price } from '../lib/timeline/build'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchGroupTimeline, fetchHouseTimeline, fetchTimeline } from '../api.js'
import { planVersion } from '../composables/useStatus.js'
import { useTimelineView } from '../composables/useTimelineView'
import { chartColors, colours, groupOfCategory } from '../lib/colors'
import { deviceLink } from '../lib/deviceLinks'
import { buildLanes, isShown, laneChips, MAX_LANES, visibleLanes } from '../lib/timeline/build'
import { expectedAsPlan } from '../lib/timeline/series'
import type { PlanGroup } from '../lib/timeline/series'
import {
  COMBINED, houseLanes, housePrice, laneSeries, planLanes, price, priceEstimateNote, priceNote, priceRange,
} from '../lib/timeline/series'
import { plotTime } from '../lib/plotTime'
import { expectedNote } from '../lib/expected'
import PlotlyChart from './PlotlyChart.js'
import InfoHint from './InfoHint.vue'
import RangeButtons from './RangeButtons.vue'

// Devices on one time axis: what was measured (full colour), now (a line),
// what the plan does next (lighter) and what its outlook expects (lightest,
// on estimated prices), with the price in a strip below.  One device is one
// lane; several are a Combined lane (the group's power) above one lane per
// device, the price once at the bottom.  The series come per device type
// (lib/timeline/series); this is the frame around them.  `house`: the whole
// house instead of devices (the Home page), its explanation behind an (i).
// `plan`: the house split by group (the Plan page): the kinds of device the
// installation has; it opens on the plan and its outlook, after a short
// look back (its own range, not kept).
interface Device { device_id: string, category?: string | null, label?: string | null }
const props = withDefaults(defineProps<{ devices?: Device[], house?: boolean, plan?: PlanGroup[] | null }>(),
  { devices: () => [], house: false, plan: null })

interface Range { label: string, view: TimelineView, title: string, focus?: boolean }
const RANGES: Range[] = [
  { label: 'Short', view: 'short', title: 'The last 12 hours and the plan' },
  { label: 'Mid', view: 'mid', title: 'The last 7 days, the plan and the outlook' },
  { label: 'Long', view: 'long', title: 'Energy per day over the last 12 months' },
]
/** The Plan page's own range first: the plan and its outlook after the last hours. */
const PLAN_RANGE: Range = { label: 'Plan', view: 'mid', title: 'The last hours, the plan and the outlook', focus: true }
const FOCUS_BACK_MS = 6 * 3_600_000
const planMode = computed(() => props.plan != null)
const ranges = computed(() => (planMode.value ? [PLAN_RANGE, ...RANGES] : RANGES))
const houseMode = computed(() => props.house || planMode.value)

const shared = useTimelineView()
// The Plan page keeps its range to itself; every other timeline shares one.
const pageRange = ref<Range>(PLAN_RANGE)
const view = computed<TimelineView>(() => (planMode.value ? pageRange.value.view : shared.view.value))
const focus = computed(() => planMode.value && !!pageRange.value.focus)
const ids = computed(() => props.devices.map(d => d.device_id))
const isGroup = computed(() => ids.value.length > 1)
const data = ref<GroupTimeline | null>(null)
const pending = ref<TimelineView | null>(null)
const loaded = ref(false)
/** Layers the user switched on or off (not kept across pages); the others
 *  are as their series say for the data shown. */
const on = ref<Record<string, boolean>>({})
/** All device lanes open, not only the largest. */
const showAll = ref(false)
let request = 0
let timer: ReturnType<typeof setInterval> | undefined

async function load(v: TimelineView = view.value) {
  if (!ids.value.length && !houseMode.value) return
  const mine = ++request
  pending.value = v
  try {
    const resp = houseMode.value
      ? { group: null as unknown as TimelineData, devices: [await fetchHouseTimeline(v) as TimelineData] }
      : isGroup.value
      ? await fetchGroupTimeline(ids.value, v) as GroupTimeline
      : { group: null as unknown as TimelineData, devices: [await fetchTimeline(ids.value[0], v) as TimelineData] }
    if (mine !== request) return // a newer click won
    data.value = resp
  } catch {
    /* keep what is shown */
  }
  if (mine === request) pending.value = null
  loaded.value = true
}
function pick(r: Range) {
  if (planMode.value) pageRange.value = r
  else shared.setView(r.view)
}
onMounted(() => { load(); timer = setInterval(() => load(), 5 * 60_000) })
onUnmounted(() => clearInterval(timer))
watch(view, v => load(v))
watch(planVersion, () => load())
watch(() => ids.value.join(','), () => { on.value = {}; data.value = null; loaded.value = false; load() })

const active = computed(() => (planMode.value
  ? pageRange.value
  : RANGES.find(r => r.view === (pending.value ?? view.value)) ?? RANGES[0]))
const shownView = computed(() => data.value?.devices[0]?.view ?? view.value)

/** What the devices are together, when they are of one kind. */
const kind = computed(() => {
  const cats = new Set(props.devices.map(d => d.category ?? null))
  return cats.size === 1 ? [...cats][0] : null
})

// A phone: lower lanes, so the house stays within about 420 px.
const phone = ref(typeof window !== 'undefined' && window.matchMedia('(max-width: 640px)').matches)

const allLanes = computed<{ device: Lane[], combined: Lane | null, price: Price | null }>(() => {
  const d = data.value
  if (!d) return { device: [], combined: null, price: null }
  const colors = chartColors()
  const tone = (dev: Device) => colours().device(dev.device_id, groupOfCategory(dev.category))
  if (houseMode.value) {
    const t = d.devices[0]
    if (!t || t.device_id !== null) return { device: [], combined: null, price: null }
    const specs = planMode.value ? planLanes(t, props.plan ?? []) : houseLanes(t)
    const lanes: Lane[] = specs.map(l => ({
      key: l.key, title: l.title, to: (l as { to?: string }).to ?? null, data: t, descriptors: l.descriptors,
      ctx: { category: null, colors, stack: true }, px: l.px[phone.value ? 1 : 0],
    }))
    // The strip names the tariffs (a fixed one with its price).
    const priced = { ...t, tariff: { ...t.tariff, label: priceNote(t) || t.tariff.label } }
    return { device: lanes, combined: null, price: { data: priced, descriptor: housePrice, under: [priceRange] } }
  }
  const byId = new Map(d.devices.map(t => [t.device_id, t]))
  if (!isGroup.value) {
    const dev = props.devices[0]
    const t = d.devices[0]
    if (!t || t.device_id !== dev.device_id) return { device: [], combined: null, price: null }
    return {
      device: [{ key: dev.device_id, title: null, data: t, descriptors: laneSeries(dev.category),
        ctx: { category: dev.category ?? null, colors, color: tone(dev) } }],
      combined: null,
      price: { data: t, descriptor: price, under: [priceRange] },
    }
  }
  // Each device has its one colour (lib/colors), in the Combined lane and in its own.
  const parts: Part[] = props.devices.map(dev => ({
    id: dev.device_id, label: dev.label ?? dev.device_id, color: tone(dev) }))
  const device: Lane[] = props.devices.flatMap((dev, i) => {
    const t = byId.get(dev.device_id)
    return t
      ? [{ key: dev.device_id, title: parts[i].label, to: deviceLink(dev), data: t,
          descriptors: laneSeries(dev.category), ctx: { category: dev.category ?? null, colors, color: parts[i].color } }]
      : []
  })
  // The devices stacked in their colours in the Combined lane.
  const combined: Lane = { key: 'combined', title: 'Combined', data: d.group, descriptors: COMBINED,
    ctx: { category: kind.value, colors, parts } }
  return { device, combined, price: { data: d.group, descriptor: price, under: [priceRange] } }
})
/** Each device's colour as drawn ("id=#rrggbb,…"), for tests. */
const deviceColours = computed(() => allLanes.value.device.filter(l => l.ctx.color).map(l => `${l.key}=${l.ctx.color}`).join(','))
/** The lanes with their layers (for the chips); a lane none of whose series
 *  is on is left out of the chart (the Plan page's solar and grid). */
const chipLanes = computed<Lane[]>(() => {
  const { device, combined } = allLanes.value
  if (houseMode.value) return device
  const open = visibleLanes(device, showAll.value)
  return combined ? [combined, ...open] : open
})
const lanes = computed<Lane[]>(() => chipLanes.value.filter(l => l.descriptors.some(d => isShown(d, l.data, on.value))))
const hidden = computed(() => allLanes.value.device.length - (lanes.value.length - (allLanes.value.combined ? 1 : 0)))

const chart = computed(() => {
  if (!lanes.value.length) return null
  const built = buildLanes(lanes.value, allLanes.value.price, on.value, chartColors(),
    houseMode.value && phone.value ? { stripPx: 50 } : {})
  const d = lanes.value[0].data
  // The plan in focus: from a few hours back to the end of the outlook
  // (double-click shows the whole week).
  if (focus.value && d.view === 'mid') {
    const from = Math.max(new Date(d.start).getTime(), new Date(d.now).getTime() - FOCUS_BACK_MS)
    const xaxis = built.layout.xaxis as Record<string, unknown>
    built.layout.xaxis = { ...xaxis, range: [plotTime(new Date(from).toISOString()), plotTime(d.end)] }
    // The few hours back leave no room for "measured" and "now" next to the
    // first lane's title: the line and "plan" after it say where now is.
    const annotations = (built.layout.annotations ?? []) as { text?: string }[]
    built.layout.annotations = annotations.filter(a => a.text !== 'now' && a.text !== 'measured')
  }
  return built
})
const layerChips = computed(() => (chipLanes.value.length ? laneChips(chipLanes.value, allLanes.value.price, on.value) : []))
function toggle(key: string) {
  on.value = { ...on.value, [key]: !(layerChips.value.find(c => c.key === key)?.on) }
}

const hasPrice = computed(() => chart.value?.shown.some(d => d.axis === 'price') ?? false)
const height = computed(() => `${chart.value?.height ?? 290}px`)
const primary = computed<TimelineData | null>(() => (isGroup.value && !houseMode.value ? data.value?.group : data.value?.devices[0]) ?? null)
/** How the estimated prices were made, when the strip shows some. */
const estimateNote = computed(() => (hasPrice.value && primary.value ? priceEstimateNote(primary.value) : ''))
const hasOutlook = computed(() => primary.value?.segments.some(s => s.kind === 'outlook') ?? false)
const derived = computed(() => data.value?.devices.some(t => t.derived) ?? false)
/** Cars that are not plugged in: when each is expected (the dashed line in
 *  the chart) or why it has no plan, one note each above the chart. */
const expectedNotes = computed(() => {
  const d = data.value
  if (!d) return []
  const cars = houseMode.value
    ? (d.devices[0]?.expected_cars ?? []).map(c => ({ label: c.label, expected: c.expected, not: c.not_expected }))
    : d.devices.map((t, i) => ({ label: props.devices[i]?.label ?? t.device_id, expected: t.expected, not: t.not_expected }))
  const named = houseMode.value || props.devices.length > 1
  return cars.flatMap((c) => {
    const text = expectedNote(c.expected, c.not)
    return text ? [named ? `${c.label}: ${text}` : text] : []
  })
})
/** A device Nornwatt does not control: ahead, its plan is what it is expected to consume. */
const forecastAhead = computed(() => data.value?.devices.some(t => expectedAsPlan(t)) ?? false)

const stepHint = computed(() => {
  const d = primary.value
  if (!d) return ''
  if (d.view === 'long') return 'Energy per day.'
  if (d.derived) return 'Hourly values.'
  return d.view === 'short' ? '5-minute averages, the plan in its own steps.' : 'Hourly averages.'
})
</script>

<template>
  <div
    class="full panel device-timeline" :data-testid="planMode ? 'plan-timeline' : houseMode ? 'house-timeline' : 'device-timeline'" :data-view="shownView"
    :data-lanes="lanes.map(l => l.key).join(',')" :data-price="hasPrice ? 'shown' : 'hidden'"
    :data-colours="deviceColours"
  >
    <div class="panel-head">
      <slot name="title"><h3>Timeline</h3></slot>
      <InfoHint v-if="planMode" label="About this chart" data-testid="house-timeline-hint">
        What the house does by group: the household with solar as a line over it, the batteries (charging up,
        discharging down, the level on the right), the cars and heating and cooling, each in a lane of its own; a
        lane's title opens its page. Full colour: measured · lighter: plan<template v-if="hasOutlook"> ·
        lightest: outlook, on estimated prices</template>. {{ stepHint }} The price strip shows the import price.
        Drag to move in time, pinch or Ctrl + scroll to zoom, double-click to see everything.
      </InfoHint>
      <InfoHint v-else-if="houseMode" label="About this chart" data-testid="house-timeline-hint">
        Consumption, stacked by what it is for, with solar as a line over it: the part under the line is what solar
        covers. The house takes solar first; what solar has left charges the batteries (the Battery lane, charging up,
        discharging down, the level on the right) or goes to the grid. Full colour: measured · lighter: plan<template v-if="hasOutlook"> ·
        lightest: outlook, on estimated prices</template>. {{ stepHint }} The price strip shows the import price; a
        tariff of its own with a fixed price is named with it. Drag to move in time, pinch or Ctrl + scroll to zoom,
        double-click to see everything.
      </InfoHint>
      <span class="ev-actions-spacer" />
      <RangeButtons :ranges="ranges" :active="active" @pick="pick" />
    </div>
    <div v-if="layerChips.length || (!houseMode && allLanes.device.length > MAX_LANES)" class="timeline-chips" role="group" aria-label="Layers">
      <button
        v-for="c in layerChips" :key="c.key" type="button"
        :class="['timeline-chip', c.on ? 'on' : '']" :aria-pressed="c.on" :data-testid="'timeline-chip-' + c.key"
        @click="toggle(c.key)"
      >
        {{ c.label }}
      </button>
      <button
        v-if="!houseMode && allLanes.device.length > MAX_LANES" type="button" class="timeline-chip timeline-lanes"
        :aria-pressed="showAll" data-testid="timeline-show-all" @click="showAll = !showAll"
      >
        {{ showAll ? `Show the ${MAX_LANES} largest` : `Show all ${allLanes.device.length} devices` }}
      </button>
    </div>
    <p v-for="note in expectedNotes" :key="note" class="chart-hint" style="margin:0 0 4px" data-testid="timeline-expected">{{ note }}</p>
    <PlotlyChart v-if="chart && chart.traces.length" :traces="chart.traces" :layout="chart.layout" :height="height" />
    <p v-else class="text-muted-foreground py-6 text-sm">
      {{ loaded ? 'Nothing recorded or planned in this range yet.' : 'Loading…' }}
    </p>
    <p v-if="isGroup && hidden > 0" class="panel-hint" data-testid="timeline-hidden-lanes">
      The Combined lane counts all {{ allLanes.device.length }} devices; {{ hidden }} with the least energy in this range
      have no lane of their own until you show all.
    </p>
    <p v-if="derived" class="panel-hint" data-testid="history-derived">
      <template v-if="isGroup">
        Some of these consumers have no meter of their own. Shown for them is what is left of the measured consumption
        after the consumers with their own meter, per hour, from Home Assistant.
      </template>
      <template v-else>
        This consumer has no meter of its own. Shown is what is left of the measured consumption after the
        consumers with their own meter, per hour, from Home Assistant.
      </template>
    </p>
    <p v-if="estimateNote" class="chart-hint" data-testid="timeline-price-note">{{ estimateNote }}</p>
    <p v-if="!houseMode" class="chart-hint">
      <template v-if="shownView !== 'long'">
        Full colour: measured · lighter: plan<template v-if="hasOutlook"> · lightest: outlook, on estimated prices</template>.
      </template>
      <template v-if="forecastAhead">A device Nornwatt does not control shows what it is expected to consume as its plan (“Expected (not controlled)”). </template>
      {{ stepHint }} Drag to move in time, pinch or Ctrl + scroll to zoom, double-click to see everything.
    </p>
  </div>
</template>

<style scoped>
.device-timeline { margin-bottom: 22px; }
.timeline-chips { display: flex; flex-wrap: wrap; gap: 6px; margin: -2px 0 8px; }
.timeline-chip {
  padding: 2px 10px; border: 1px solid var(--border); border-radius: 999px; background: none;
  font-size: .76rem; font-weight: 500; color: var(--muted-foreground);
}
.timeline-chip:hover { background: var(--accent); color: var(--foreground); }
.timeline-chip.on { border-color: var(--primary); color: var(--foreground); background: var(--accent); }
.timeline-chip.on::before { content: '✓ '; }
.timeline-lanes { margin-left: auto; }
</style>
