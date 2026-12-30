// The individual devices of the Energy dashboard: what runs of each, and what
// fetching the dashboard now came to, in words.
import type { ConfigResult, DashboardEntry, DashboardSync } from '../api'
import { t } from '../i18n'

const names = (list: string[] | undefined) => (list ?? []).join(', ')

/** What runs of an entry, in words (empty: the row says it already). */
export function stateText(e: Pick<DashboardEntry, 'state'>): string {
  return e.state === 'own' || e.state === 'left_out' ? '' : t(`settings.dashboard.state.${e.state}`)
}

/** One sentence on what fetching the dashboard came to.  *labelOf*: a device's name. */
export function syncSentence(r: ConfigResult<DashboardSync>, labelOf: (id: string | null) => string): string {
  const text = !r.ok
    ? t('settings.dashboard.sync.failed', { reason: r.errors.join(' ').replace(/\.$/, '') })
    : !r.reachable
        ? t('settings.dashboard.sync.unreachable')
        : !r.enabled ? t('settings.dashboard.sync.off') : r.empty ? t('settings.dashboard.sync.empty') : changes(r, labelOf)
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}.`
}

function changes(r: DashboardSync, labelOf: (id: string | null) => string): string {
  const parts: string[] = []
  if (r.new?.length) parts.push(t('settings.dashboard.sync.new', { names: names(r.new) }))
  if (r.measured?.length) parts.push(t('settings.dashboard.sync.measured', { names: names(r.measured) }))
  if (r.changed?.length) parts.push(t('settings.dashboard.sync.changed', { names: names(r.changed) }))
  if (r.gone?.length) parts.push(t('settings.dashboard.sync.gone', { names: names(r.gone) }))
  if (!parts.length) parts.push(t('settings.dashboard.sync.upToDate'))
  const skipped = (r.not_used ?? []).map(u => u.reason === 'own'
    ? t('settings.dashboard.sync.own', { name: u.name, device: labelOf(u.device_id) })
    : t('settings.dashboard.sync.noLearning', { name: u.name }))
  if (skipped.length) parts.push(t('settings.dashboard.sync.notUsed', { list: skipped.join(', ') }))
  return parts.join('; ')
}
