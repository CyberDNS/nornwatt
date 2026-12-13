<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '../composables/usePowerFlow'
import type { PlanGroup } from '../lib/timeline/series'
import { Info } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchControllable, fetchPlan, fetchSavingsDays, triggerPlanRefresh } from '../api.js'
import DeviceTimeline from '../components/DeviceTimeline.vue'
import { useLiveDevices } from '../composables/useLiveDevices'
import { planning, planVersion } from '../composables/useStatus.js'
import { COMING_HOURS, comingNext } from '../lib/comingNext'
import { fmtDateTime, fmtWhen } from '../lib/format'
import { purposeOf } from '../lib/purposes'
import { savedWords, toneClass } from '../lib/savings'

// The plan: what Nornwatt will do, and why.  The house on one timeline (a
// lane per group, the price below), what changes next across all devices,
// and what the active plan expects to save.  The details are on each
// group's and device's page.
/* eslint-disable @typescript-eslint/no-explicit-any */
const status = inject('status') as Ref<Status | null>
const plan = ref<any | null>(null)
const controllable = ref<any[]>([])
const savingDays = ref<any[]>([])
const loaded = ref(false)
const refreshing = ref(false)
const now = ref(new Date())
let timer: ReturnType<typeof setInterval> | undefined

async function refresh() {
  try {
    const [p, c, s] = await Promise.all([fetchPlan(), fetchControllable(), fetchSavingsDays(1).catch(() => null)])
    plan.value = p
    controllable.value = c?.devices ?? []
    savingDays.value = s?.days ?? []
  } catch (e) {
    console.error('PlanView refresh failed', e)
  } finally {
    now.value = new Date()
    loaded.value = true
  }
}
async function triggerRefresh() {
  refreshing.value = true
  try { await triggerPlanRefresh() } catch (e) { console.error(e) }
  await refresh()
  refreshing.value = false
}
onMounted(() => { refresh(); timer = setInterval(refresh, 60_000) })
onUnmounted(() => clearInterval(timer))
// Refetch the moment the server publishes a new plan.
watch(planVersion, refresh)

const planMeta = computed(() => (plan.value?.created_at
  ? `Plan created: ${fmtDateTime(plan.value.created_at)} · step ${plan.value.step_minutes} min`
  : loaded.value ? 'No plan yet' : ''))

// ── the timeline: a lane per group the installation has ──
const live = useLiveDevices(status)
const groups = computed<PlanGroup[]>(() => {
  const purposes = new Set([...live.value, ...controllable.value].map(d => purposeOf(d)))
  return [
    ...(purposes.has('storage') ? ['battery' as const] : []),
    ...(purposes.has('mobility') ? ['cars' as const] : []),
    ...(purposes.has('heating_cooling') ? ['heating' as const] : []),
  ]
})

// ── coming next ──
const coming = computed(() => comingNext(controllable.value, now.value))

// ── planned saving: the active plan's expectation per day to come ──
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
function dayName(iso: string): string {
  const [y, m, d] = iso.split('-').map(Number)
  const day = new Date(y, m - 1, d)
  const today = new Date(now.value.getFullYear(), now.value.getMonth(), now.value.getDate())
  const diff = Math.round((day.getTime() - today.getTime()) / 86_400_000)
  if (diff === 0) return 'Rest of today'
  if (diff === 1) return 'Tomorrow'
  return `${WEEKDAYS[day.getDay()]} ${String(d).padStart(2, '0')}.${String(m).padStart(2, '0')}.`
}
const planned = computed(() => savingDays.value
  .filter(d => d.planned != null)
  .map(d => ({ date: d.date as string, name: dayName(d.date), words: savedWords(d.planned) })))
</script>

<template>
  <div class="plan-page">
    <div class="view-toolbar">
      <p class="footnote" style="margin:0" data-testid="plan-meta">{{ planMeta }}</p>
      <span class="ev-actions-spacer" />
      <button class="btn btn-neutral" :disabled="refreshing || planning" @click="triggerRefresh">
        {{ refreshing ? '…' : '↺ Refresh plan' }}
      </button>
    </div>

    <div class="plan-grid">
      <DeviceTimeline :plan="groups" class="area-timeline">
        <template #title><h2>The plan</h2></template>
      </DeviceTimeline>

      <section class="panel area-next" aria-label="Coming next" data-testid="plan-coming-next">
        <h2>Coming next</h2>
        <ol v-if="coming.items.length" class="coming">
          <li v-for="c in coming.items" :key="c.deviceId + c.at.toISOString()" data-testid="coming-item">
            <span class="coming-when">{{ fmtWhen(c.at, now) }}</span>
            <span class="coming-what">
              <RouterLink :to="c.to" class="coming-device">{{ c.label }}</RouterLink>
              {{ c.text }}
            </span>
            <PopoverRoot v-if="c.reason">
              <PopoverTrigger class="ctrl-why" aria-label="Why?" title="Why?" data-testid="coming-why">
                <Info :size="15" />
              </PopoverTrigger>
              <PopoverPortal>
                <PopoverContent side="bottom" align="end" :side-offset="4" class="ctrl-reason">
                  {{ c.reason }}
                </PopoverContent>
              </PopoverPortal>
            </PopoverRoot>
          </li>
        </ol>
        <p v-else-if="loaded" class="panel-hint" style="margin:0" data-testid="coming-none">
          <template v-if="controllable.length">Nothing changes in the next {{ COMING_HOURS }} hours.</template>
          <template v-else>Nornwatt runs no device yet, so nothing is planned to change.</template>
        </p>
        <p v-if="coming.more" class="panel-hint coming-more" data-testid="coming-more">
          {{ coming.more }} more in the next {{ COMING_HOURS }} hours: each device's page has its whole plan.
        </p>
      </section>

      <section class="panel area-saving" aria-label="Planned saving" data-testid="plan-saving">
        <div class="panel-head">
          <h2>Planned saving</h2>
          <span class="ev-actions-spacer" />
          <RouterLink to="/savings" class="section-link">Savings ›</RouterLink>
        </div>
        <dl v-if="planned.length" class="planned">
          <div v-for="d in planned" :key="d.date" :data-testid="'planned-' + d.date">
            <dt>{{ d.name }}</dt>
            <dd :class="toneClass(d.words.tone)">{{ d.words.text }}</dd>
          </div>
        </dl>
        <p v-else-if="loaded" class="panel-hint" style="margin:0">No planned saving yet.</p>
        <p class="panel-hint planned-hint">
          A forecast: what the active plan expects to save against the house without Nornwatt. Every new plan
          works it out again, so the days are not added up.
        </p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.plan-grid { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr);
  grid-template-areas: "timeline" "next" "saving"; }
@media (min-width: 1000px) {
  .plan-grid { grid-template-columns: minmax(0, 1.6fr) minmax(0, 1fr); grid-template-areas: "timeline timeline" "next saving";
    align-items: start; }
}
.plan-grid > * { min-width: 0; margin-bottom: 0; }
.plan-grid :deep(.device-timeline) { margin-bottom: 0; }
.area-timeline { grid-area: timeline; }
.area-next { grid-area: next; }
.area-saving { grid-area: saving; }
.coming { list-style: none; margin: 0; padding: 0; }
.coming li { display: flex; align-items: baseline; gap: 10px; padding: 6px 0; border-top: 1px solid var(--border); font-size: .86rem; }
.coming li:first-child { border-top: none; }
.coming-when { flex: 0 0 7.5em; color: var(--muted-foreground); font-variant-numeric: tabular-nums; }
.coming-what { flex: 1; min-width: 0; }
.coming-device { font-weight: 600; margin-right: 2px; }
.coming .ctrl-why { align-self: center; }
.coming-more { margin: 6px 0 0; }
.planned { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 12px 18px; margin: 0; }
.planned dt { color: var(--muted-foreground); font-size: .76rem; }
.planned dd { font-size: 1.2rem; font-weight: 650; font-variant-numeric: tabular-nums; margin: 0; }
.planned-hint { margin: 10px 0 0; }
</style>
