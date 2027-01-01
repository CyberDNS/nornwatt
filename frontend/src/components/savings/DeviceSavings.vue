<script setup lang="ts">
import DetailsFold from '../DetailsFold.vue'
import InfoHint from '../InfoHint.vue'
import { ChevronRight } from '@lucide/vue'
import { computed, nextTick, onMounted, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import SavingsTimeline from './SavingsTimeline.vue'
import { useSavings } from '../../composables/useSavings'
import { fmt } from '../../lib/format'
import { fmtMoney } from '../../lib/money'
import { heldAmountWords, measuredWords, toneClass, windowTitle } from '../../lib/savings'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { useSavingsProfiles } from '../../stores/savingsProfile'
import { savingsRange } from '../../stores/savingsRange'

// What savings groups saved, the Savings page's timeline limited to them: one
// group (*group*: the batteries together, a charger id or a device id) on a
// device's page, or the page's devices together (*members*: [{ id, label, to,
// anchor }], one figure row each linking to its page) on a group page.  The
// figures are the Savings page's: what is settled, and beside it the money
// held for later (paid by one house before the other, not counted yet).  A device Nornwatt does not control has nothing
// to show here; the section then says so (`reason`).
/** A group with its own row of figures: its page and the row's anchor. */
interface Member { id: string, label?: string, to?: string, anchor?: string }

const props = withDefaults(defineProps<{
  /** The group id of /api/savings: "batteries", a charger id or a device id. */
  group?: string | null
  /** Several groups on one timeline, each with a row of figures. */
  members?: Member[] | null
  /** The section's title; "What it saved" by default. */
  title?: string | null
  /** The id of the section, for links from the Savings page (#saved). */
  anchor?: string
  /** Why there is nothing to show, for a device without a savings group. */
  reason?: string | null
  /** Why there is nothing, behind an "i" next to the reason. */
  reasonHint?: string | null
}>(), { group: null, members: null, title: null, anchor: 'saved', reason: null, reasonHint: null })

const route = useRoute()
const heading = computed(() => props.title ?? t('savings.device.title'))
const { loaded, load, figures, groups, totals } = useSavings()
onMounted(() => load())

const known = (id: string) => groups.value.some(g => g.id === id)
// What the devices of these groups do in the comparison profile shown.
const { shown: profile } = useSavingsProfiles()
const behaviour = computed(() => groups.value.filter(g => ids.value.includes(g.id)).flatMap(g => g.baseline ?? []))
const shown = computed<Member[]>(() => (props.members ?? (props.group ? [{ id: props.group }] : [])).filter(m => known(m.id)))
const ids = computed(() => shown.value.map(m => m.id))

const WINDOWS = [1, 3, 7]
const rows = computed(() => shown.value.map(m => ({
  ...m,
  figures: WINDOWS.map(days => {
    const f = figures.value.find(x => x.days === days)
    // A group with nothing measured in the window shows a dash, the reason behind the "i".
    return { days, name: windowTitle(days),
      words: measuredWords(f?.by_group?.[m.id], f ? (f.group_states?.[m.id] ?? f.state) : 'not_measured', f?.since, true) }
  }),
  // The amount held now waits for the group's state up to now (the 7-day figure).
  open: (() => {
    const w = figures.value.find(x => x.days === 7)
    return heldAmountWords(figures.value.find(x => x.days === 1)?.held_by_group?.[m.id]?.open ?? 0,
      w ? (w.group_states?.[m.id] ?? w.state) : 'not_measured', w?.since)
  })(),
})))
// The batteries' saving is net of their wear; this is that part of it over the
// range shown, as on the Savings page (+ = cycled less than without Nornwatt).
const wear = computed(() => props.group === 'batteries' && totals.value && groups.value.find(g => g.id === 'batteries')?.wear
  ? (totals.value.uncontrolled_wear ?? 0) - (totals.value.real_wear ?? 0) : null)

// A link from the Savings page points at this section, or at a device's row.
watch([loaded, ids], async () => {
  if (!loaded.value) return
  const hash = route.hash.slice(1)
  if (hash !== props.anchor && !shown.value.some(m => m.anchor === hash)) return
  await nextTick()
  document.getElementById(hash)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}, { immediate: true })
</script>

<template>
  <div v-if="loaded && shown.length" :id="anchor" class="full panel" data-testid="device-savings">
    <div class="panel-head"><h3>{{ heading }}<InfoHint v-if="group === 'batteries'">{{ $t('savings.device.batteriesTogether') }}</InfoHint></h3></div>
    <SavingsTimeline :groups="ids" />
    <div class="savings-rows">
      <component :is="m.to ? RouterLink : 'div'" v-for="m in rows" :key="m.id" :id="m.anchor" :to="m.to" class="savings-row"
                 :data-testid="`device-savings-row-${m.id}`">
        <span v-if="m.label" class="savings-row-name">{{ m.label }}</span>
        <dl class="savings-row-figures">
          <div v-for="f in m.figures" :key="f.days" :data-testid="`device-savings-figure-${f.days}d`">
            <dt>{{ f.name }}</dt>
            <dd :class="toneClass(f.words.tone)">{{ f.words.text }}<InfoHint v-if="f.words.hint" :label="f.words.hint">{{ f.words.hint }}</InfoHint></dd>
          </div>
          <div class="savings-row-open" data-testid="device-savings-open">
            <dt>{{ $t('savings.held.title') }}</dt>
            <dd>{{ m.open.text }}<InfoHint v-if="m.open.hint" :label="m.open.hint">{{ m.open.hint }}</InfoHint></dd>
          </div>
        </dl>
        <ChevronRight v-if="m.to" class="savings-row-chevron" :size="16" />
      </component>
    </div>
    <DetailsFold v-if="behaviour.length || wear != null" id="savings.device">
      <ul v-if="behaviour.length" class="savings-behaviour" data-testid="device-savings-profile">
        <li v-for="b in behaviour" :key="b.device_id">
          <i18n-t v-if="profile" keypath="savings.device.behaviourProfile" scope="global">
            <template #profile>{{ backendText(profile.name) }}</template>
            <template #device><b>{{ b.label }}</b></template>
            <template #text>{{ backendText(b.text) }}</template>
          </i18n-t>
          <i18n-t v-else keypath="savings.device.behaviourDefault" scope="global">
            <template #device><b>{{ b.label }}</b></template>
            <template #text>{{ backendText(b.text) }}</template>
          </i18n-t>
        </li>
      </ul>
      <p v-if="wear != null" class="footnote" style="margin-bottom:0">
        <span v-if="wear != null" data-testid="device-savings-wear">
          <i18n-t v-if="savingsRange.days === 1" keypath="savings.device.wearToday" scope="global">
            <template #amount><b :class="wear > 0 ? 'ok' : wear < 0 ? 'bad' : ''">{{ fmtMoney(wear, true) }}</b></template>
          </i18n-t>
          <i18n-t v-else keypath="savings.device.wearOver" :plural="savingsRange.days" scope="global">
            <template #n>{{ fmt(savingsRange.days) }}</template>
            <template #amount><b :class="wear > 0 ? 'ok' : wear < 0 ? 'bad' : ''">{{ fmtMoney(wear, true) }}</b></template>
          </i18n-t>
        </span>
        <InfoHint>{{ $t('savings.device.wearExplain') }}</InfoHint>
      </p>
    </DetailsFold>
  </div>
  <p v-else-if="loaded && reason" :id="anchor" class="section-note" data-testid="device-savings-none">
    <b>{{ $t('savings.device.noneTitle', { title: heading }) }}</b> {{ reason }}<InfoHint v-if="reasonHint">{{ reasonHint }}</InfoHint>
  </p>
</template>

<style scoped>
.savings-rows { margin-top: 10px; }
.savings-row { display: flex; align-items: center; gap: 12px; padding: 8px 0; border-top: 1px solid var(--border);
  color: inherit; text-decoration: none; flex-wrap: wrap; }
.savings-row:first-child { border-top: none; }
a.savings-row:hover .savings-row-name { text-decoration: underline; }
.savings-row-name { font-weight: 600; min-width: 8em; flex: 1 1 8em; }
.savings-row-figures { display: flex; gap: 8px 22px; margin: 0; flex-wrap: wrap; flex: 2 1 auto; }
.savings-row-figures dt { color: var(--muted-foreground); font-size: .76rem; }
.savings-row-figures dd { font-size: 1.1rem; font-weight: 650; font-variant-numeric: tabular-nums; margin: 0; }
.savings-row-open dd { color: var(--muted-foreground); font-weight: 500; }
.savings-row-chevron { color: var(--muted-foreground); flex: none; }
.details-body .savings-behaviour { border-top: none; margin-top: 0; padding-top: 0; }
.savings-behaviour { list-style: none; margin: 8px 0 0; padding: 8px 0 0; border-top: 1px solid var(--border);
  font-size: .82rem; color: var(--muted-foreground); }
.panel-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
</style>
