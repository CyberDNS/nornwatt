// The Support page's problem report: a pre-filled GitHub issue (the problem
// report form, .github/ISSUE_TEMPLATE/bug_report.yml) and the support bundle
// file the user attaches to it.  No token is needed: the user reviews and
// submits the issue on GitHub.  What goes into the issue stays English
// whatever the language of the UI: the form's choices (category, install
// type) must match the problem report form, and the maintainers read it.

import { t } from '../i18n'
import { fmtSize } from './format'
import { regional, wallString } from './regional'
export const CATEGORIES = [
  { id: 'plan', issue: 'Plan (optimizer)' },
  { id: 'control', issue: 'Control (setpoints sent to devices)' },
  { id: 'savings', issue: 'Savings' },
  { id: 'device', issue: 'Device (reading or controlling a device)' },
  { id: 'ui', issue: 'UI' },
  { id: 'other', issue: 'Other' },
] as const

export type CategoryId = typeof CATEGORIES[number]['id']

/** How a category reads in the form ("Which part?"). */
export function categoryLabel(id: CategoryId): string {
  return {
    plan: () => t('support.category.plan'),
    control: () => t('support.category.control'),
    savings: () => t('support.category.savings'),
    device: () => t('support.category.device'),
    ui: () => t('support.category.ui'),
    other: () => t('support.category.other'),
  }[id]()
}

const INSTALL_TYPES: Record<string, string> = {
  addon: 'Home Assistant add-on',
  docker: 'Docker container',
  other: 'Other (from source, …)',
}

export interface ProblemReport {
  title: string
  category: CategoryId
  whatHappened: string
  expected: string
  start: Date
  end: Date
}

export interface IssueContext {
  issueUrl: string
  template: string
  version: string
  installType: string
  bundleName: string | null
  encrypted: boolean
}

// GitHub refuses URLs much longer than 8 kB; the text fields share what is left
// after the rest of the URL.  Longer texts go into the bundle (its manifest
// holds them in full) and the issue says so.
export const MAX_URL_LENGTH = 8000
const MORE = '\n\n… (the full text is in the support bundle)'

/** "2026-11-30 14:00 – 20:00 (Europe/Luxembourg)", in the installation's
 *  time zone.  A fixed form for the maintainers who read the issue, not a
 *  display: it does not follow the region. */
export function formatWindow(start: Date, end: Date, timeZone?: string): string {
  const tz = timeZone ?? regional().zone
  const fmt = (d: Date, withDate: boolean) => {
    const wall = wallString(d, false, tz)
    return withDate ? wall.slice(0, 16) : wall.slice(11, 16)
  }
  const sameDay = fmt(start, true).slice(0, 10) === fmt(end, true).slice(0, 10)
  return `${fmt(start, true)} – ${fmt(end, !sameDay)} (${tz})`
}

function bundleNote(ctx: IssueContext): string {
  if (!ctx.bundleName) return ''
  const how = ctx.encrypted
    ? 'It is encrypted: only the Nornwatt maintainers can read it.'
    : 'It is anonymised but not encrypted: anyone can read it.'
  return `Support bundle: drag \`${ctx.bundleName}\` from your downloads into this field. ${how}`
}

/** The URL of a new issue with the problem report form filled in. */
export function issueUrl(report: ProblemReport, ctx: IssueContext, timeZone?: string): string {
  const fixed: Record<string, string> = {
    template: ctx.template,
    title: `bug: ${report.title.trim() || 'problem report'}`,
    version: ctx.version,
    install_type: INSTALL_TYPES[ctx.installType] ?? INSTALL_TYPES.other,
    category: CATEGORIES.find(c => c.id === report.category)?.issue ?? 'Other',
    time_window: formatWindow(report.start, report.end, timeZone),
    support_bundle: bundleNote(ctx),
  }
  const build = (what: string, expected: string) => {
    const q = new URLSearchParams({ ...fixed, what_happened: what, expected })
    return `${ctx.issueUrl}?${q}`
  }
  let what = report.whatHappened.trim()
  let expected = report.expected.trim()
  let url = build(what, expected)
  // Shorten the longer of the two texts until the URL fits.
  while (url.length > MAX_URL_LENGTH && (what.length > 200 || expected.length > 200)) {
    const over = url.length - MAX_URL_LENGTH
    if (what.length >= expected.length) what = cut(what, over)
    else expected = cut(expected, over)
    url = build(what, expected)
  }
  return url
}

function cut(text: string, over: number): string {
  const base = text.endsWith(MORE) ? text.slice(0, -MORE.length) : text
  // Encoded text is up to ~3x longer than the text itself (non-ASCII ~6-9x).
  const keep = Math.max(200, base.length - Math.ceil(over / 3) - MORE.length - 20)
  return base.slice(0, keep) + MORE
}

/** The file name from a Content-Disposition header. */
export function fileNameOf(disposition: string | null, fallback: string): string {
  const m = disposition?.match(/filename="?([^";]+)"?/i)
  return m ? m[1] : fallback
}

/** "1.2 MB", "830 kB", "512 B". */
export const formatSize = fmtSize
