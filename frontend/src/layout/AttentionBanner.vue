<script setup lang="ts">
import type { Ref } from 'vue'
import type { Status } from '@/composables/usePowerFlow'
import { ArrowRight, CircleAlert, TriangleAlert, X } from '@lucide/vue'
import { computed, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { fetchConfigState, reloadConfig } from '@/api.js'
import { Button } from '@/components/ui/button'
import type { Alert } from '@/lib/alerts'
import { bannerAlerts } from '@/lib/alerts'
import { fmtWhen } from '@/lib/format'
import { configRevision } from '@/stores/configState'

// Things that need the user's attention, on every page, with a way to fix them.
const status = inject('status') as Ref<Status | null>
const statusError = inject('statusError') as Ref<string | null>
const refresh = inject('refresh') as () => Promise<void>
const route = useRoute()

interface Notice {
  id: string
  tone: 'danger' | 'warning'
  text: string
  detail?: string
  /** A list of problems, one per line. */
  items?: string[]
  action?: { label: string, to?: string, run?: () => void | Promise<void> }
  dismissible: boolean
  /** Kind of the alert a notice stands for. */
  alert?: string
}

// More alerts than this are summed up in one line.
const MAX_ALERTS = 3
// Dismissing hides this occurrence; the same problem coming back shows again.
const alertId = (a: Alert) => `alert:${a.key}:${a.since}`

// ── config.yaml edited on disk but not applied ──
const pendingReload = ref(false)
const applying = ref(false)
const applyErrors = ref<string[]>([])
let timer: ReturnType<typeof setInterval> | undefined

async function checkConfig() {
  try {
    pendingReload.value = !!(await fetchConfigState()).pending_reload
  } catch {
    /* an older server without the endpoint, or unreachable: nothing to report */
  }
}
async function applyConfig() {
  applying.value = true
  const res = await reloadConfig()
  applying.value = false
  applyErrors.value = res.ok ? [] : res.errors
  if (res.ok) configRevision.value++
  await checkConfig()
  refresh()
}
onMounted(() => { checkConfig(); timer = setInterval(checkConfig, 60_000) })
onUnmounted(() => clearInterval(timer))
// Saving in Settings and coming back to the tab are the moments it changes.
watch(configRevision, checkConfig)
watch(() => route.path, checkConfig)

// ── dismissed for this browser session ──
const dismissed = ref<Set<string>>(new Set())
try {
  dismissed.value = new Set(JSON.parse(sessionStorage.getItem('nornwatt.dismissed') ?? '[]'))
} catch { /* storage blocked */ }
function dismiss(id: string) {
  dismissed.value = new Set([...dismissed.value, id])
  try { sessionStorage.setItem('nornwatt.dismissed', JSON.stringify([...dismissed.value])) } catch { /* storage blocked */ }
}

const notices = computed<Notice[]>(() => {
  const out: Notice[] = []
  if (statusError.value) {
    out.push({
      id: 'offline', tone: 'danger', text: 'Nornwatt is not reachable.', detail: statusError.value,
      action: { label: 'Retry', run: refresh }, dismissible: false,
    })
  }
  if (pendingReload.value) {
    out.push({
      id: 'pending-config', tone: 'warning',
      text: 'config.yaml was changed on disk and is not applied yet.',
      detail: applyErrors.value.join(' · ') || undefined,
      action: { label: applying.value ? 'Applying…' : 'Apply now', run: applyConfig }, dismissible: false,
    })
  }
  const s = status.value
  const configuration = s?.configuration
  if (configuration?.state === 'configuration_needed') {
    const unreadable = configuration.problems.some(p => p.includes('not valid YAML'))
    out.push({
      id: 'configuration-needed', tone: 'danger',
      text: configuration.problems.length === 1
        ? 'config.yaml has a problem. Nothing is planned or controlled until it is fixed.'
        : `config.yaml has ${configuration.problems.length} problems. Nothing is planned or controlled until they are fixed.`,
      items: configuration.problems,
      action: route.path.startsWith('/settings') ? undefined
        : { label: 'Fix in settings', to: unreadable ? '/settings/file' : '/settings' },
      dismissible: false,
    })
  }
  if (s?.dry_run) {
    out.push({
      id: 'dry-run', tone: 'warning',
      text: 'Dry run is on: Nornwatt plans, but does not control any device.',
      action: { label: 'Open settings', to: '/settings/system' }, dismissible: true,
    })
  }
  // What the health checks found (#67): devices that do not answer or do not
  // follow, devices released by the fail-safe, failed planning, missing prices …
  // The most serious ones here, all of them on the Alerts page.
  // (The Alerts page lists them itself.)
  const alerts = route.path === '/alerts' ? []
    : bannerAlerts(s?.alerts).filter(a => !dismissed.value.has(alertId(a)))
  for (const a of alerts.slice(0, MAX_ALERTS)) {
    out.push({
      id: alertId(a), tone: a.severity === 'critical' ? 'danger' : 'warning', text: `${a.title}.`,
      detail: [`Since ${fmtWhen(a.since)}`, a.message].filter(Boolean).join(' · '),
      action: a.link && a.link !== route.path ? { label: 'Open', to: a.link } : undefined,
      dismissible: true, alert: a.kind,
    })
  }
  if (alerts.length > MAX_ALERTS) {
    const more = alerts.length - MAX_ALERTS
    out.push({
      id: 'more-alerts', tone: 'warning', text: `${more} more ${more === 1 ? 'alert' : 'alerts'}.`,
      action: { label: 'Show all', to: '/alerts' }, dismissible: false,
    })
  }
  return out.filter(n => !dismissed.value.has(n.id))
})
</script>

<template>
  <div v-if="notices.length" class="mx-auto flex w-full max-w-[1500px] flex-col gap-2 px-4 pt-4 md:px-6" data-testid="attention">
    <div
      v-for="n in notices" :key="n.id" role="alert" :data-notice="n.id.split(':')[0]" :data-alert="n.alert"
      class="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border px-3.5 py-2.5 text-sm"
      :class="n.tone === 'danger' ? 'border-danger/40 bg-danger-soft text-danger' : 'border-warning/40 bg-warning-soft text-warning'"
    >
      <component :is="n.tone === 'danger' ? CircleAlert : TriangleAlert" class="size-4.5 shrink-0" />
      <span class="min-w-0 flex-1 basis-60">
        <span class="font-medium">{{ n.text }}</span>
        <span v-if="n.detail" class="mt-0.5 block text-xs opacity-80 [overflow-wrap:anywhere]">{{ n.detail }}</span>
        <ul v-if="n.items?.length" class="mt-1 list-disc space-y-0.5 pl-4 text-xs [overflow-wrap:anywhere]" data-testid="config-problems">
          <li v-for="item in n.items" :key="item">{{ item }}</li>
        </ul>
      </span>
      <template v-if="n.action">
        <Button
          v-if="n.action.to" as-child size="sm"
          :class="n.tone === 'danger' ? 'bg-danger hover:bg-danger/90 text-white' : 'bg-warning hover:bg-warning/90 text-background'"
        >
          <RouterLink :to="n.action.to">{{ n.action.label }} <ArrowRight class="size-3.5" /></RouterLink>
        </Button>
        <Button
          v-else size="sm" :disabled="applying"
          :class="n.tone === 'danger' ? 'bg-danger hover:bg-danger/90 text-white' : 'bg-warning hover:bg-warning/90 text-background'"
          @click="n.action.run?.()"
        >
          {{ n.action.label }}
        </Button>
      </template>
      <button
        v-if="n.dismissible" type="button" class="rounded p-1 opacity-70 hover:opacity-100" aria-label="Dismiss"
        @click="dismiss(n.id)"
      >
        <X class="size-4" />
      </button>
    </div>
  </div>
</template>
