<script setup lang="ts">
import type { Alert, AlertsPayload } from '../lib/alerts'
import { ChevronRight, CircleAlert, CircleCheck, Info, TriangleAlert } from '@lucide/vue'
import { computed, onMounted, ref, watch } from 'vue'
import InfoHint from '../components/InfoHint.vue'
import { RouterLink } from 'vue-router'
import { fetchAlerts, readableError } from '../api'
import RangeButtons from '../components/RangeButtons.vue'
import { labelOf } from '../stores/status'
import { alertDuration, deviceHealth, SEVERITY_PILL, severityFrom, severityLabel } from '../lib/alerts'
import { deviceLink } from '../lib/deviceLinks'
import { fmt, fmtDateTime, fmtWhen } from '../lib/format'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { injectStatus } from '../composables/useStatus'
import { usePolling } from '../composables/usePolling'

// What needs attention: the alerts of the health checks.  Now: the active
// ones; where they are sent; the state of every device that is watched; and
// the past: the alerts that are over.
const status = injectStatus()

const ranges = computed(() => [
  { h: 24, label: t('common.duration.hours', { n: fmt(24) }, 24) },
  { h: 168, label: t('alerts.page.range.days', { n: fmt(7) }, 7) },
  { h: 720, label: t('alerts.page.range.days', { n: fmt(30) }, 30) },
])
const hours = ref(168)
const range = computed(() => ranges.value.find(r => r.h === hours.value))
const pick = (r: { h: number }) => { hours.value = r.h }
const data = ref<AlertsPayload | null>(null)
const error = ref('')

async function load() {
  try {
    data.value = await fetchAlerts(hours.value)
    error.value = ''
  } catch (e) {
    error.value = readableError(e)
  }
}
onMounted(load)
watch(hours, load)

// The active alerts come with the live status; the rest is read again
// whenever one is raised or cleared.
const active = computed<Alert[]>(() => status.value?.alerts?.active ?? data.value?.active ?? [])
watch(() => active.value.map(a => a.key + a.severity).join('|'), load)

const now = ref(Date.now())
usePolling(() => { now.value = Date.now() }, 30_000, { immediate: false })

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
    <div v-if="error" class="panel ev-error">{{ $t('alerts.page.loadFailed', { error }) }}</div>

    <!-- Now -->
    <div class="panel full" data-testid="alerts-active">
      <h2>{{ $t('alerts.page.active') }}</h2>
      <div v-if="!active.length" class="text-success flex items-center gap-2 py-1 text-sm font-medium" data-testid="alerts-none">
        <CircleCheck class="size-4.5" /> {{ $t('alerts.page.none') }}
      </div>
      <div v-else class="flex flex-col">
        <div
          v-for="a in active" :key="a.key" :data-alert="a.kind"
          class="border-border flex flex-wrap items-start gap-x-3 gap-y-1.5 border-t py-3 first:border-t-0 first:pt-1"
        >
          <component :is="ICON[a.severity]" class="mt-0.5 size-4.5 shrink-0" :class="TONE[a.severity]" />
          <div class="min-w-0 flex-1 basis-64">
            <div class="font-medium [overflow-wrap:anywhere]">{{ backendText(a.title) }}</div>
            <div v-if="a.message" class="text-muted-foreground mt-0.5 text-sm whitespace-pre-line [overflow-wrap:anywhere]">{{ backendText(a.message) }}</div>
            <div class="text-muted-foreground mt-1 text-xs">
              {{ $t('alerts.page.sinceFor', { when: fmtWhen(a.since), duration: alertDuration(a, now) }) }}
            </div>
          </div>
          <span :class="['pill', SEVERITY_PILL[a.severity]]">{{ severityLabel(a.severity) }}</span>
          <RouterLink v-if="a.link" :to="a.link" class="section-link" style="margin-left:0">{{ $t('alerts.page.open') }}</RouterLink>
        </div>
      </div>
    </div>

    <!-- Where alerts go -->
    <div v-if="channels" class="panel full" data-testid="alerts-channels">
      <div class="panel-head">
        <h2>{{ $t('alerts.channels.title') }}</h2>
        <RouterLink class="section-link" to="/settings/alerts">{{ $t('alerts.channels.change') }}</RouterLink>
      </div>
      <p v-if="dryRun" class="panel-hint">
        {{ $t('alerts.channels.dryRun') }} <InfoHint>{{ $t('alerts.channels.dryRunHint') }}</InfoHint>
      </p>
      <div class="link-list">
        <div class="link-row">
          <span class="link-row-main">Nornwatt</span>
          <span class="link-row-sub hidden sm:inline">{{ $t('alerts.channels.nornwattSub') }}</span>
          <span class="pill pill-ok">{{ $t('alerts.channels.on') }}</span>
        </div>
        <div class="link-row">
          <span class="link-row-main">{{ $t('alerts.channels.homeAssistant') }}</span>
          <span class="link-row-sub hidden sm:inline">
            {{ channels.homeassistant ? severityFrom(channels.homeassistant.min_severity) : $t('alerts.channels.homeAssistantOff') }}
          </span>
          <span :class="['pill', channels.homeassistant ? 'pill-ok' : 'pill-off']">{{ channels.homeassistant ? $t('alerts.channels.on') : $t('alerts.channels.off') }}</span>
        </div>
        <div class="link-row">
          <span class="link-row-main">{{ $t('alerts.channels.push') }}</span>
          <span class="link-row-sub hidden sm:inline">
            {{ channels.push ? `${channels.push.target} · ${severityFrom(channels.push.min_severity)}` : $t('alerts.channels.pushOff') }}
          </span>
          <span :class="['pill', channels.push ? 'pill-ok' : 'pill-off']">{{ channels.push ? $t('alerts.channels.on') : $t('alerts.channels.off') }}</span>
        </div>
        <div class="link-row">
          <span class="link-row-main">{{ $t('alerts.channels.entities') }}</span>
          <span class="link-row-sub hidden sm:inline">
            {{ channels.mqtt ? $t('alerts.channels.entitiesOn') : $t('alerts.channels.entitiesOff') }}
          </span>
          <span :class="['pill', channels.mqtt ? 'pill-ok' : 'pill-off']">{{ channels.mqtt ? $t('alerts.channels.on') : $t('alerts.channels.off') }}</span>
        </div>
      </div>
    </div>

    <!-- Devices -->
    <div v-if="devices.length" class="panel full" data-testid="alerts-devices">
      <h2>{{ $t('alerts.devices.title') }} <InfoHint>{{ $t('alerts.devices.hint') }}</InfoHint></h2>
      <div class="link-list">
        <RouterLink v-for="d in devices" :key="d.device_id" :to="linkOf(d.device_id)" class="link-row">
          <span class="link-row-main">{{ d.label }}</span>
          <span class="link-row-sub hidden sm:inline">{{ d.alerts.length ? backendText(d.alerts[0].title) : d.watched.join(', ') }}</span>
          <span v-if="d.alerts.length" :class="['pill', SEVERITY_PILL[d.alerts[0].severity]]">{{ severityLabel(d.alerts[0].severity) }}</span>
          <span v-else class="pill pill-ok">{{ $t('alerts.devices.ok') }}</span>
          <ChevronRight class="link-row-chevron" />
        </RouterLink>
      </div>
    </div>

    <!-- Past -->
    <div class="panel full" data-testid="alerts-history">
      <div class="panel-head">
        <h2>{{ $t('alerts.history.title') }}</h2>
        <RangeButtons :ranges="ranges" :active="range" @pick="pick" />
      </div>
      <div v-if="!data" class="text-muted-foreground py-2 text-sm">{{ $t('alerts.history.loading') }}</div>
      <div v-else-if="!data.history.length" class="text-muted-foreground py-2 text-sm">{{ $t('alerts.history.none') }}</div>
      <div v-else class="table-scroll">
        <table class="w-full text-sm">
          <thead>
            <tr class="text-muted-foreground text-left text-xs">
              <th class="py-1.5 pr-3 font-medium">{{ $t('alerts.history.alert') }}</th>
              <th class="py-1.5 pr-3 font-medium">{{ $t('alerts.history.severity') }}</th>
              <th class="py-1.5 pr-3 font-medium">{{ $t('alerts.history.from') }}</th>
              <th class="py-1.5 pr-3 font-medium">{{ $t('alerts.history.until') }}</th>
              <th class="py-1.5 font-medium">{{ $t('alerts.history.lasted') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in data.history" :key="a.key + a.since" class="border-border border-t align-top">
              <td class="py-1.5 pr-3" :title="backendText(a.message)">{{ backendText(a.title) }}</td>
              <td class="py-1.5 pr-3"><span :class="['pill', SEVERITY_PILL[a.severity]]">{{ severityLabel(a.severity) }}</span></td>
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
