// What needs the user's attention, on every page, with a way to fix it: the
// warnings of the bar at the bottom (layout/StatusBar.vue).  Nothing of it
// stands in a page; a new one shows as a strip just above the bar.
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { fetchConfigState, reloadConfig } from '../api'
import type { Alert } from '../lib/alerts'
import { bannerAlerts } from '../lib/alerts'
import { carWillMiss } from '../lib/deviceNow'
import { fmt, fmtWhen } from '../lib/format'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { configRevision } from '../stores/configState'
import { vehicles } from '../stores/inventory'
import { injectRefresh, injectStatus, injectStatusError } from './useStatus'
import { usePolling } from './usePolling'

export interface Notice {
  /** Stable per occurrence: an alert that clears and comes back is a new one. */
  id: string
  /** danger: critical (red, its own symbol and word); warning: amber. */
  tone: 'danger' | 'warning'
  text: string
  detail?: string
  /** A list of problems, one per line. */
  items?: string[]
  action?: { label: string, to?: string, run?: () => void | Promise<void> }
  /** What kind of notice it is (data-notice), and the alert's kind. */
  kind: string
  alert?: string
}

/** More alerts than this are summed up in one line. */
export const MAX_ALERTS = 3
const alertId = (a: Alert) => `alert:${a.key}:${a.since}`

export function useNotices() {
  const status = injectStatus()
  const statusError = injectStatusError()
  const refresh = injectRefresh()
  const route = useRoute()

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

  const notices = computed<Notice[]>(() => {
    const out: Notice[] = []
    if (statusError.value) {
      out.push({
        id: 'offline', kind: 'offline', tone: 'danger', text: t('alerts.banner.offline'), detail: statusError.value,
        action: { label: t('alerts.banner.retry'), run: refresh },
      })
    }
    const s = status.value
    const configuration = s?.configuration
    if (configuration?.state === 'configuration_needed') {
      const unreadable = configuration.problems.some(p => p.includes('not valid YAML'))
      out.push({
        id: 'configuration-needed', kind: 'configuration-needed', tone: 'danger',
        text: t('alerts.banner.configProblems', { n: fmt(configuration.problems.length) }, configuration.problems.length),
        items: configuration.problems.map(backendText),
        action: route.path.startsWith('/settings') ? undefined
          : { label: t('alerts.banner.fixInSettings'), to: unreadable ? '/settings/file' : '/settings' },
      })
    }
    // What the health checks found: devices that do not answer or do not
    // follow, devices released by the fail-safe, failed planning, missing
    // prices …  The most serious first; all of them on the Alerts page.
    const alerts = [...bannerAlerts(s?.alerts)]
      .sort((a, b) => (a.severity === 'critical' ? 0 : 1) - (b.severity === 'critical' ? 0 : 1))
    for (const a of alerts.slice(0, MAX_ALERTS)) {
      const title = backendText(a.title)
      out.push({
        id: alertId(a), kind: 'alert', alert: a.kind, tone: a.severity === 'critical' ? 'danger' : 'warning',
        text: /[.?!]$/.test(title) ? title : t('alerts.banner.alertTitle', { title }),
        detail: [t('alerts.banner.since', { when: fmtWhen(a.since) }), backendText(a.message)].filter(Boolean).join(' · '),
        action: a.link && a.link !== route.path ? { label: t('alerts.banner.open'), to: a.link } : undefined,
      })
    }
    if (alerts.length > MAX_ALERTS) {
      const more = alerts.length - MAX_ALERTS
      out.push({
        id: 'more-alerts', kind: 'more-alerts', tone: 'warning', text: t('alerts.banner.moreAlerts', { n: fmt(more) }, more),
        action: { label: t('alerts.banner.showAll'), to: '/alerts' },
      })
    }
    // A plugged-in car the plan cannot bring to its goal in time.
    for (const car of vehicles.value) {
      const miss = carWillMiss(car)
      if (!miss) continue
      const to = `/cars/${encodeURIComponent(car.vehicle_id)}`
      out.push({
        id: `car-goal:${car.vehicle_id}:${car.goal?.target_by ?? ''}`, kind: 'car-goal', tone: 'warning',
        text: t('shell.nowBar.carWillMiss', { car: car.label ?? car.vehicle_id, miss }),
        action: route.path !== to ? { label: t('alerts.banner.open'), to } : undefined,
      })
    }
    // What the user set up or chose comes after the problems found.
    if (pendingReload.value) {
      out.push({
        id: 'pending-config', kind: 'pending-config', tone: 'warning',
        text: t('alerts.banner.pendingConfig'),
        detail: applyErrors.value.map(backendText).join(' · ') || undefined,
        action: { label: applying.value ? t('alerts.banner.applying') : t('alerts.banner.applyNow'), run: applyConfig },
      })
    }
    if (s?.dry_run) {
      out.push({
        id: 'dry-run', kind: 'dry-run', tone: 'warning', text: t('alerts.banner.dryRun'),
        action: { label: t('alerts.banner.openSettings'), to: '/settings/control' },
      })
    }
    // Critical ones first, in their order.
    return [...out.filter(n => n.tone === 'danger'), ...out.filter(n => n.tone !== 'danger')]
  })

  /** How many warnings: the summed-up line counts as the alerts it stands for. */
  const count = computed(() => notices.value.filter(n => n.kind !== 'more-alerts').length
    + Math.max(0, bannerAlerts(status.value?.alerts).length - MAX_ALERTS))

  /** Info alerts: no warning, only on the Alerts page; the bar shows their
   *  number quietly, apart from the warnings. */
  const hints = computed(() => (status.value?.alerts?.active ?? []).filter(a => a.severity === 'info').length)

  return { notices, count, hints, applying }
}
