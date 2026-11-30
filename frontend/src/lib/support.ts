// The Support page's problem report: a pre-filled GitHub issue (the problem
// report form, .github/ISSUE_TEMPLATE/bug_report.yml) and the support bundle
// file the user attaches to it.  No token is needed: the user reviews and
// submits the issue on GitHub.

export const CATEGORIES = [
  { id: 'plan', label: 'Plan', issue: 'Plan (optimizer)' },
  { id: 'control', label: 'Control', issue: 'Control (setpoints sent to devices)' },
  { id: 'savings', label: 'Savings', issue: 'Savings' },
  { id: 'device', label: 'A device', issue: 'Device (reading or controlling a device)' },
  { id: 'ui', label: 'Web UI', issue: 'UI' },
  { id: 'other', label: 'Something else', issue: 'Other' },
] as const

export type CategoryId = typeof CATEGORIES[number]['id']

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

/** "2026-11-30 14:00 – 20:00 (Europe/Luxembourg)", in the browser's time zone. */
export function formatWindow(start: Date, end: Date, timeZone?: string): string {
  const tz = timeZone ?? Intl.DateTimeFormat().resolvedOptions().timeZone
  const fmt = (d: Date, withDate: boolean) => {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
      timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hour12: false,
    }).formatToParts(d).map(p => [p.type, p.value]))
    const time = `${parts.hour}:${parts.minute}`
    return withDate ? `${parts.year}-${parts.month}-${parts.day} ${time}` : time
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
export function formatSize(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} kB`
  return `${(bytes / 1_000_000).toFixed(1)} MB`
}
