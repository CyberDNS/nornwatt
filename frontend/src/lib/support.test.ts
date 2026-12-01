import { describe, expect, it } from 'vitest'
import { fileNameOf, formatSize, formatWindow, issueUrl, MAX_URL_LENGTH, type ProblemReport } from './support'

const ctx = {
  issueUrl: 'https://github.com/CyberDNS/nornwatt/issues/new',
  template: 'bug_report.yml',
  version: '0.2.1-dev.20261130',
  installType: 'addon',
  bundleName: 'nornwatt-support-20261130-1900-encrypted.zip',
  encrypted: true,
}
const report: ProblemReport = {
  title: 'Battery charged from the grid at peak price',
  category: 'plan',
  whatHappened: 'At 17:00 the battery charged with 2 kW.',
  expected: 'It should discharge.',
  start: new Date('2026-11-30T14:00:00Z'),
  end: new Date('2026-11-30T19:00:00Z'),
}

describe('problem report issue', () => {
  it('fills the fields of the problem report form', () => {
    const url = new URL(issueUrl(report, ctx, 'Europe/Luxembourg'))
    expect(url.origin + url.pathname).toBe(ctx.issueUrl)
    const q = url.searchParams
    expect(q.get('template')).toBe('bug_report.yml')
    expect(q.get('title')).toBe('bug: Battery charged from the grid at peak price')
    expect(q.get('version')).toBe('0.2.1-dev.20261130')
    expect(q.get('install_type')).toBe('Home Assistant add-on')
    expect(q.get('category')).toBe('Plan (optimizer)')
    expect(q.get('time_window')).toBe('2026-11-30 15:00 – 20:00 (Europe/Luxembourg)')
    expect(q.get('what_happened')).toBe(report.whatHappened)
    expect(q.get('expected')).toBe(report.expected)
    expect(q.get('support_bundle')).toContain('nornwatt-support-20261130-1900-encrypted.zip')
    expect(q.get('support_bundle')).toContain('only the Nornwatt maintainers')
  })

  it('says so when the bundle is not encrypted, and leaves the field empty without one', () => {
    expect(new URL(issueUrl(report, { ...ctx, encrypted: false })).searchParams.get('support_bundle'))
      .toContain('anyone can read it')
    expect(new URL(issueUrl(report, { ...ctx, bundleName: null })).searchParams.get('support_bundle'))
      .toBe('')
  })

  it('keeps the URL under the limit by shortening the longest text', () => {
    const long = { ...report, whatHappened: 'Ünïcödé text, '.repeat(2000), expected: 'short' }
    const url = issueUrl(long, ctx)
    expect(url.length).toBeLessThanOrEqual(MAX_URL_LENGTH)
    const q = new URL(url).searchParams
    expect(q.get('what_happened')).toMatch(/full text is in the support bundle\)$/)
    expect(q.get('expected')).toBe('short')
  })

  it('shows windows over midnight with both dates', () => {
    expect(formatWindow(new Date('2026-11-30T20:00:00Z'), new Date('2026-12-01T02:00:00Z'), 'UTC'))
      .toBe('2026-11-30 20:00 – 2026-12-01 02:00 (UTC)')
  })
})

describe('helpers', () => {
  it('reads the file name of a download', () => {
    expect(fileNameOf('attachment; filename="nornwatt-support-x.zip"', 'f.zip')).toBe('nornwatt-support-x.zip')
    expect(fileNameOf(null, 'f.zip')).toBe('f.zip')
  })

  it('formats sizes', () => {
    expect(formatSize(512)).toBe('512 B')
    expect(formatSize(83_000)).toBe('83 kB')
    expect(formatSize(1_234_567)).toBe('1.2 MB')
  })
})
