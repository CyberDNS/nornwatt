<script setup lang="ts">
import type { DashboardEntry, DashboardSource, EnergyDashboard } from '../api'
import type { DashboardUse } from './dashboardUse'
import { computed, onMounted, ref, watch } from 'vue'
import { fetchEnergyDashboard, syncEnergyDashboard } from '../api'
import { fmtDateTime } from '../lib/format'
import { Switch } from '../components/ui/switch'
import { t } from '../i18n'
import FormShell from './FormShell.vue'
import SourceSetup from './SourceSetup.vue'
import { stateText, syncSentence } from './dashboardSync'
import { setUse, useOf } from './dashboardUse'
import { type Notice, notice } from './notice'
import { clone, useConfig, useConfigForm } from './useConfig'

// Devices → From Home Assistant: what Home Assistant's Energy dashboard
// describes.  The grid, solar systems and batteries are set up as devices
// (SourceSetup); its individual devices are followed, each with what Nornwatt
// does with it (`energy_dashboard:`) and what runs of it.  "Fetch now" takes a
// change of the dashboard over at once (else it arrives within minutes).
const emit = defineEmits<{ notice: [message: Notice | null] }>()

type Values = Record<string, unknown>
const cfg = useConfig()
const section = computed(() => cfg.schema.value!.sections.find(s => s.name === 'energy_dashboard')!)
const stored = computed(() => cfg.file.value?.sections.energy_dashboard ?? {})
const values = ref<Values>(clone(stored.value))
watch(() => JSON.stringify(stored.value), () => { values.value = clone(stored.value) })
const dirty = computed(() => JSON.stringify(values.value) !== JSON.stringify(stored.value))
const on = computed(() => values.value.import_consumers === true)

const entries = ref<DashboardEntry[] | null>(null)
const sources = ref<DashboardSource[]>([])
const available = ref(true)
const live = ref(true)
const status = ref<EnergyDashboard['status'] | null>(null)
async function load() {
  try {
    const got = await fetchEnergyDashboard()
    entries.value = got.entries
    sources.value = got.sources
    available.value = got.available
    live.value = got.live ?? got.available
    status.value = got.status ?? null
  } catch { available.value = false; entries.value = [] }
}
// The running devices come from an old copy of the dashboard.
const stale = computed(() => {
  const s = status.value
  if (!on.value || !s || s.fresh || !s.problem) return ''
  const since = s.read_at ? fmtDateTime(s.read_at) : null
  return since ? t(`settings.dashboard.stale.${s.problem}`, { since }) : t(`settings.dashboard.stale.${s.problem}None`)
})

const fetching = ref(false)
const fetched = ref('')
async function fetchNow() {
  fetching.value = true
  fetched.value = ''
  const res = await syncEnergyDashboard()
  fetched.value = syncSentence(res, labelOf)
  fetching.value = false
  if (res.ok && res.applied) await cfg.load()
  await load()
}
onMounted(load)

const form = useConfigForm({
  kind: 'section', id: () => 'energy_dashboard', value: () => values.value, watchSource: values, ready: () => dirty.value,
})
const labelOf = (id: string | null) => cfg.devices.value.find(d => d.id === id)?.label ?? id ?? ''
// What runs of an entry; the list's own choice (Leave out) waits for Save.
const stateOf = (e: DashboardEntry) => (useOf(e, values.value) === 'left_out' ? '' : stateText(e))
const USES: DashboardUse[] = ['appliance', 'heating_cooling', 'left_out']
// The two lists are edited in the table; the rest are expert settings.
const others = computed(() => Object.fromEntries(Object.entries(section.value.fields)
  .filter(([k]) => k === 'tariff' || k === 'learning').map(([k, s]) => [k, { ...s, when: undefined, advanced: true }])))

async function save() {
  if (!await form.save()) return
  emit('notice', notice(t('settings.dashboard.saved'), t('settings.dashboard.savedWaiting')))
  load()
}
</script>

<template>
  <SourceSetup v-if="sources.length" :sources="sources" @notice="emit('notice', $event)" @saved="load" />
  <FormShell :title="$t('settings.dashboard.devicesTitle')" :form="form" :dirty="dirty" :cancelable="false" @save="save">
    <template #note><p class="cfg-note">{{ $t('settings.dashboard.intro') }}</p></template>
    <label class="cfg-dash-switch">
      <Switch :model-value="on" data-testid="dashboard-switch" @update:model-value="values = { ...values, import_consumers: $event || undefined }" />
      <span class="cfg-name">{{ $t('settings.dashboard.switch') }}</span>
    </label>
    <p v-if="!available" class="cfg-conn-missing">{{ $t('settings.dashboard.unavailable') }}</p>
    <template v-else>
      <p v-if="!live" class="cfg-conn-missing">{{ $t('settings.dashboard.notLive') }}</p>
      <p v-else-if="stale" class="cfg-conn-missing" data-testid="dashboard-stale">{{ stale }}</p>
    </template>
    <div v-if="on && stored.import_consumers === true" class="cfg-dash-fetch">
      <button type="button" class="btn btn-neutral cfg-mini" :disabled="fetching" data-testid="dashboard-fetch" @click="fetchNow">
        {{ fetching ? $t('settings.dashboard.fetching') : $t('settings.dashboard.fetch') }}</button>
      <span class="cfg-hint" role="status" data-testid="dashboard-fetched">{{ fetched || $t('settings.dashboard.fetchHint') }}</span>
    </div>
    <p v-if="available && entries && !entries.length" class="cfg-hint">{{ $t('settings.dashboard.empty') }}</p>
    <div v-else-if="available && on && entries" class="cfg-dash" data-testid="dashboard-entries">
      <div v-for="e in entries" :key="e.stat" class="cfg-dash-row" :class="{ off: useOf(e, values) === 'left_out' }" :data-state="e.state">
        <span class="cfg-dash-name">{{ e.name }}
          <span v-if="stateOf(e)" class="cfg-dash-state" :class="e.state">{{ stateOf(e) }}</span></span>
        <span v-if="e.use === 'own' && useOf(e, values) !== 'left_out'" class="cfg-hint">
          <i18n-t keypath="settings.dashboard.own" scope="global">
            <template #device><RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: e.device_id } }">{{ labelOf(e.device_id) }}</RouterLink></template>
          </i18n-t>
        </span>
        <select v-else :value="useOf(e, values)" :aria-label="$t('settings.dashboard.useOf', { name: e.name })"
                @change="values = setUse(e, ($event.target as HTMLSelectElement).value as DashboardUse, values)">
          <option v-for="u in USES" :key="u" :value="u">{{ $t(`settings.dashboard.use.${u}`) }}</option>
        </select>
      </div>
    </div>
    <SchemaForm v-if="on" :specs="others" :model-value="values" @update:model-value="values = $event ?? {}" />
  </FormShell>
</template>
