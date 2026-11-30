<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '../composables/usePowerFlow'
import type { Alert, AlertsPayload } from '../lib/alerts'
import { ChevronRight, CircleAlert, CircleCheck, Info, TriangleAlert } from '@lucide/vue'
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { fetchAlerts } from '../api.js'
import RangeButtons from '../components/RangeButtons.vue'
import { labelOf } from '../composables/useStatus.js'
import { alertDuration, deviceHealth, SEVERITY_FROM, SEVERITY_LABEL, SEVERITY_PILL } from '../lib/alerts'
import { deviceLink } from '../lib/deviceLinks'
import { fmtDateTime, fmtWhen } from '../lib/format'

// What needs attention: the alerts of the health checks.  Now: the active
// ones; where they are sent; the state of every device that is watched; and
// the past: the alerts that are over.
const status = inject('status') as Ref<Status | null>

const RANGES = [{ h: 24, label: '24 h' }, { h: 168, label: '7 days' }, { h: 720, label: '30 days' }]
const range = ref(RANGES[1])
const hours = computed(() => range.value.h)
const data = ref<AlertsPayload | null>(null)
const error = ref('')

async function load() {
  try {
    data.value = await fetchAlerts(hours.value)
    error.value = ''
  } catch (e) {
    error.value = String((e as Error).message ?? e)
  }
}
onMounted(load)
watch(hours, load)

// The active alerts come with the live status; the rest is read again
// whenever one is raised or cleared.
const active = computed<Alert[]>(() => status.value?.alerts?.active ?? data.value?.active ?? [])
watch(() => active.value.map(a => a.key + a.severity).join('|'), load)

const now = ref(Date.now())
const timer = setInterval(() => { now.value = Date.now() }, 30_000)
onUnmounted(() => clearInterval(timer))

const ICON = { critical: CircleAlert, warning: TriangleAlert, info: Info }
const TONE = { critical: 'text-danger', warning: 'text-warning', info: 'text-muted-foreground' }

const devices = computed(() => {
  const ids = new Set((status.value?.devices ?? []).map(d => d.device_id))
  return deviceHealth(data.value?.catalog ?? [], active.value, labelOf, ids)
})
function linkOf(deviceId: string): string {
  const device = (status.value?.devices ?? []).find(d => d.device_id === deviceId)
  return device ? deviceLink(device) : `/devices/${encodeURIComponent(deviceId)}`
}

const channels = computed(() => data.value?.channels)
const dryRun = computed(() => !!status.value?.dry_run)
</script>

<template>
  <div>
    <div v-if="error" class="panel ev-error">Could not load the alerts: {{ error }}</div>

    <!-- Now -->
    <div class="panel full" data-testid="alerts-active">
      <h2>Active alerts</h2>
      <div v-if="!active.length" class="text-success flex items-center gap-2 py-1 text-sm font-medium" data-testid="alerts-none">
        <CircleCheck class="size-4.5" /> Everything Nornwatt watches is working.
      </div>
      <div v-else class="flex flex-col">
        <div
          v-for="a in active" :key="a.key" :data-alert="a.kind"
          class="border-border flex flex-wrap items-start gap-x-3 gap-y-1.5 border-t py-3 first:border-t-0 first:pt-1"
        >
          <component :is="ICON[a.severity]" class="mt-0.5 size-4.5 shrink-0" :class="TONE[a.severity]" />
          <div class="min-w-0 flex-1 basis-64">
            <div class="font-medium [overflow-wrap:anywhere]">{{ a.title }}</div>
            <div v-if="a.message" class="text-muted-foreground mt-0.5 text-sm whitespace-pre-line [overflow-wrap:anywhere]">{{ a.message }}</div>
            <div class="text-muted-foreground mt-1 text-xs">
              Since {{ fmtWhen(a.since) }} · {{ alertDuration(a, now) }}
            </div>
          </div>
          <span :class="['pill', SEVERITY_PILL[a.severity]]">{{ SEVERITY_LABEL[a.severity] }}</span>
          <RouterLink v-if="a.link" :to="a.link" class="section-link" style="margin-left:0">Open</RouterLink>
        </div>
      </div>
    </div>

    <!-- Where alerts go -->
    <div v-if="channels" class="panel full" data-testid="alerts-channels">
      <div class="panel-head">
        <h2>Where alerts are sent</h2>
        <RouterLink class="section-link" to="/settings/alerts">Change</RouterLink>
      </div>
      <p v-if="dryRun" class="panel-hint">
        Dry run is on: alerts are shown here only, so that a test does not write into the Home Assistant of the real installation.
      </p>
      <div class="link-list">
        <div class="link-row">
          <span class="link-row-main">Nornwatt</span>
          <span class="link-row-sub hidden sm:inline">this page, a notice on every page, the count in the status bar</span>
          <span class="pill pill-ok">on</span>
        </div>
        <div class="link-row">
          <span class="link-row-main">Home Assistant notifications</span>
          <span class="link-row-sub hidden sm:inline">
            {{ channels.homeassistant ? SEVERITY_FROM[channels.homeassistant.min_severity] : 'the bell in the sidebar of Home Assistant' }}
          </span>
          <span :class="['pill', channels.homeassistant ? 'pill-ok' : 'pill-off']">{{ channels.homeassistant ? 'on' : 'off' }}</span>
        </div>
        <div class="link-row">
          <span class="link-row-main">Push to a phone</span>
          <span class="link-row-sub hidden sm:inline">
            {{ channels.push ? `${channels.push.target} · ${SEVERITY_FROM[channels.push.min_severity]}` : 'no notification service chosen' }}
          </span>
          <span :class="['pill', channels.push ? 'pill-ok' : 'pill-off']">{{ channels.push ? 'on' : 'off' }}</span>
        </div>
        <div class="link-row">
          <span class="link-row-main">Entities in Home Assistant</span>
          <span class="link-row-sub hidden sm:inline">
            {{ channels.mqtt ? 'a problem sensor per alert, for your own automations and dashboards' : 'needs an MQTT broker under Connections' }}
          </span>
          <span :class="['pill', channels.mqtt ? 'pill-ok' : 'pill-off']">{{ channels.mqtt ? 'on' : 'off' }}</span>
        </div>
      </div>
    </div>

    <!-- Devices -->
    <div v-if="devices.length" class="panel full" data-testid="alerts-devices">
      <h2>Devices</h2>
      <p class="panel-hint">Every device Nornwatt watches, and what it watches it for.</p>
      <div class="link-list">
        <RouterLink v-for="d in devices" :key="d.device_id" :to="linkOf(d.device_id)" class="link-row">
          <span class="link-row-main">{{ d.label }}</span>
          <span class="link-row-sub hidden sm:inline">{{ d.alerts.length ? d.alerts[0].title : d.watched.join(', ') }}</span>
          <span v-if="d.alerts.length" :class="['pill', SEVERITY_PILL[d.alerts[0].severity]]">{{ SEVERITY_LABEL[d.alerts[0].severity] }}</span>
          <span v-else class="pill pill-ok">OK</span>
          <ChevronRight class="link-row-chevron" />
        </RouterLink>
      </div>
    </div>

    <!-- Past -->
    <div class="panel full" data-testid="alerts-history">
      <div class="panel-head">
        <h2>Past alerts</h2>
        <RangeButtons :ranges="RANGES" :active="range" @pick="range = $event" />
      </div>
      <div v-if="!data" class="text-muted-foreground py-2 text-sm">Loading…</div>
      <div v-else-if="!data.history.length" class="text-muted-foreground py-2 text-sm">No alerts in this time.</div>
      <div v-else class="table-scroll">
        <table class="w-full text-sm">
          <thead>
            <tr class="text-muted-foreground text-left text-xs">
              <th class="py-1.5 pr-3 font-medium">Alert</th>
              <th class="py-1.5 pr-3 font-medium">Severity</th>
              <th class="py-1.5 pr-3 font-medium">From</th>
              <th class="py-1.5 pr-3 font-medium">Until</th>
              <th class="py-1.5 font-medium">Lasted</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in data.history" :key="a.key + a.since" class="border-border border-t align-top">
              <td class="py-1.5 pr-3" :title="a.message">{{ a.title }}</td>
              <td class="py-1.5 pr-3"><span :class="['pill', SEVERITY_PILL[a.severity]]">{{ SEVERITY_LABEL[a.severity] }}</span></td>
              <td class="py-1.5 pr-3 whitespace-nowrap tabular-nums">{{ fmtDateTime(a.since) }}</td>
              <td class="py-1.5 pr-3 whitespace-nowrap tabular-nums">{{ a.cleared_at ? fmtDateTime(a.cleared_at) : '' }}</td>
              <td class="py-1.5 whitespace-nowrap tabular-nums">{{ alertDuration(a) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
