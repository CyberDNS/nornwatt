<script setup lang="ts">
import type { PlanGroup } from '../lib/timeline/series'
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import type { Plan, SavingsDay } from '../api'
import { fetchPlan, fetchSavingsDays, triggerPlanRefresh } from '../api'
import { chosenProfile } from '../stores/savingsProfile'
import ComingNextList from '../components/devices/ComingNextList.vue'
import DeviceTimeline from '../components/devices/DeviceTimeline.vue'
import { useControllable } from '../composables/useControllable'
import { useLiveDevices } from '../composables/useLiveDevices'
import { usePolling } from '../composables/usePolling'
import { planning, planVersion } from '../stores/status'
import { COMING_HOURS, comingNext } from '../lib/comingNext'
import { fmt, fmtDateTime, fmtDayDate } from '../lib/format'
import { localDay, startOfToday } from '../lib/plotTime'
import { purposeOf } from '../lib/purposes'
import { savedWords, toneClass } from '../lib/savings'
import { injectStatus } from '../composables/useStatus'
import { t } from '../i18n'

// The plan: what Nornwatt will do, and why.  The house on one timeline (a
// lane per group, the price below), what changes next across all devices,
// and what the active plan expects to save.  The details are on each
// group's and device's page.
const status = injectStatus()
const plan = ref<Plan | null>(null)
const { devices: controllable, loaded: planLoaded, now, refresh: refreshControllable } = useControllable()
const savingDays = ref<SavingsDay[]>([])
const ownLoaded = ref(false)
const loaded = computed(() => ownLoaded.value && planLoaded.value)
const refreshing = ref(false)

async function refresh() {
  try {
    const [p, s] = await Promise.all([fetchPlan(), fetchSavingsDays(1, chosenProfile.value).catch(() => null)])
    plan.value = p
    savingDays.value = s?.days ?? []
  } catch (e) {
    console.error('PlanView refresh failed', e)
  } finally {
    ownLoaded.value = true
  }
}
async function triggerRefresh() {
  refreshing.value = true
  try { await triggerPlanRefresh() } catch (e) { console.error(e) }
  await Promise.all([refresh(), refreshControllable()])
  refreshing.value = false
}
usePolling(refresh, 60_000)
// Refetch the moment the server publishes a new plan.
watch(planVersion, refresh)
watch(chosenProfile, refresh)

const planMeta = computed(() => (plan.value?.created_at
  ? t('plan.meta', { created: fmtDateTime(plan.value.created_at), step: fmt(plan.value.step_minutes) })
  : loaded.value ? t('plan.noPlan') : ''))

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
function dayName(iso: string): string {
  const day = localDay(iso)
  const diff = Math.round((day.getTime() - startOfToday(now.value).getTime()) / 86_400_000)
  if (diff === 0) return t('plan.saving.restOfToday')
  if (diff === 1) return t('plan.saving.tomorrow')
  return fmtDayDate(day, true)
}
const planned = computed(() => savingDays.value
  .filter(d => d.planned != null)
  .map(d => ({ date: d.date, name: dayName(d.date), words: savedWords(d.planned) })))
</script>

<template>
  <div class="plan-page">
    <div class="view-toolbar">
      <p class="footnote" style="margin:0" data-testid="plan-meta">{{ planMeta }}</p>
      <span class="ev-actions-spacer" />
      <button class="btn btn-neutral" :disabled="refreshing || planning" @click="triggerRefresh">
        {{ refreshing ? '…' : $t('plan.refresh') }}
      </button>
    </div>

    <div class="plan-grid">
      <DeviceTimeline :plan="groups" class="area-timeline">
        <template #title><h2>{{ $t('plan.title') }}</h2></template>
      </DeviceTimeline>

      <section class="panel area-next" :aria-label="$t('plan.comingNext.title')" data-testid="plan-coming-next">
        <h2>{{ $t('plan.comingNext.title') }}</h2>
        <ComingNextList :items="coming.items" :more="coming.more" :now="now" :loaded="loaded">
          <template v-if="controllable.length">{{ $t('plan.comingNext.nothing', { n: fmt(COMING_HOURS) }, COMING_HOURS) }}</template>
          <template v-else>{{ $t('plan.comingNext.noDevice') }}</template>
        </ComingNextList>
      </section>

      <section class="panel area-saving" :aria-label="$t('plan.saving.title')" data-testid="plan-saving">
        <div class="panel-head">
          <h2>{{ $t('plan.saving.title') }}</h2>
          <span class="ev-actions-spacer" />
          <RouterLink to="/savings" class="section-link">{{ $t('plan.saving.link') }}</RouterLink>
        </div>
        <dl v-if="planned.length" class="planned">
          <div v-for="d in planned" :key="d.date" :data-testid="'planned-' + d.date">
            <dt>{{ d.name }}</dt>
            <dd :class="toneClass(d.words.tone)">{{ d.words.text }}</dd>
          </div>
        </dl>
        <p v-else-if="loaded" class="panel-hint" style="margin:0">{{ $t('plan.saving.none') }}</p>
        <p class="panel-hint planned-hint">
          {{ $t('plan.saving.hint') }}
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
.planned { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: 12px 18px; margin: 0; }
.planned dt { color: var(--muted-foreground); font-size: .76rem; }
.planned dd { font-size: 1.2rem; font-weight: 650; font-variant-numeric: tabular-nums; margin: 0; }
.planned-hint { margin: 10px 0 0; }
</style>
