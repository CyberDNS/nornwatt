<script setup lang="ts">
import { ArrowRight, CircleAlert, TriangleAlert, X } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { fetchConfigState, reloadConfig } from '@/api'
import { Button } from '@/components/ui/button'
import type { Alert } from '@/lib/alerts'
import { bannerAlerts } from '@/lib/alerts'
import { fmt, fmtWhen } from '@/lib/format'
import { t } from '@/i18n'
import { backendText } from '@/i18n/backend'
import { configRevision } from '@/stores/configState'
import { injectStatus, injectStatusError, injectRefresh } from '@/composables/useStatus'
import { usePolling } from '@/composables/usePolling'

// Things that need the user's attention, on every page, with a way to fix them.
const status = injectStatus()
const statusError = injectStatusError()
const refresh = injectRefresh()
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
usePolling(checkConfig, 60_000)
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
      id: 'offline', tone: 'danger', text: t('alerts.banner.offline'), detail: statusError.value,
      action: { label: t('alerts.banner.retry'), run: refresh }, dismissible: false,
    })
  }
  if (pendingReload.value) {
    out.push({
      id: 'pending-config', tone: 'warning',
      text: t('alerts.banner.pendingConfig'),
      detail: applyErrors.value.map(backendText).join(' · ') || undefined,
      action: { label: applying.value ? t('alerts.banner.applying') : t('alerts.banner.applyNow'), run: applyConfig }, dismissible: false,
    })
  }
  const s = status.value
  const configuration = s?.configuration
  if (configuration?.state === 'configuration_needed') {
    const unreadable = configuration.problems.some(p => p.includes('not valid YAML'))
    out.push({
      id: 'configuration-needed', tone: 'danger',
      text: t('alerts.banner.configProblems', { n: fmt(configuration.problems.length) }, configuration.problems.length),
      items: configuration.problems.map(backendText),
      action: route.path.startsWith('/settings') ? undefined
        : { label: t('alerts.banner.fixInSettings'), to: unreadable ? '/settings/file' : '/settings' },
      dismissible: false,
    })
  }
  if (s?.dry_run) {
    out.push({
      id: 'dry-run', tone: 'warning',
      text: t('alerts.banner.dryRun'),
      action: { label: t('alerts.banner.openSettings'), to: '/settings/control' }, dismissible: true,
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
      id: alertId(a), tone: a.severity === 'critical' ? 'danger' : 'warning', text: /[.?!]$/.test(backendText(a.title)) ? backendText(a.title) : t('alerts.banner.alertTitle', { title: backendText(a.title) }),
      detail: [t('alerts.banner.since', { when: fmtWhen(a.since) }), backendText(a.message)].filter(Boolean).join(' · '),
      action: a.link && a.link !== route.path ? { label: t('alerts.banner.open'), to: a.link } : undefined,
      dismissible: true, alert: a.kind,
    })
  }
  if (alerts.length > MAX_ALERTS) {
    const more = alerts.length - MAX_ALERTS
    out.push({
      id: 'more-alerts', tone: 'warning', text: t('alerts.banner.moreAlerts', { n: fmt(more) }, more),
      action: { label: t('alerts.banner.showAll'), to: '/alerts' }, dismissible: false,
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
        v-if="n.dismissible" type="button" class="rounded p-1 opacity-70 hover:opacity-100" :aria-label="$t('alerts.banner.dismiss')"
        @click="dismiss(n.id)"
      >
        <X class="size-4" />
      </button>
    </div>
  </div>
</template>
