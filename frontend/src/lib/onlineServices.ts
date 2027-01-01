// The texts of Settings → Online services: what a service is used for, what
// it receives, how often and its last contact, in plain words.
import type { OnlineContact, OnlineUse } from '../api/onlineServices'
import { t, te } from '../i18n'
import { fmtDuration, fmtWhen } from './format'

const at = 'settings.online'

/** What the setting uses the service for. */
export function purposeText(use: OnlineUse): string {
  const key = `${at}.purpose.${use.purpose}`
  return te(key) ? t(key) : use.purpose
}

/** One thing the service receives, with the values as they are sent. */
export function sentText(sent: OnlineUse['sends'][number]): string {
  const key = `${at}.sends.${sent.what}`
  return te(key) ? t(key, sent.values) : sent.what
}

/** How often the service is contacted for this use. */
export function oftenText(often: OnlineUse['often']): string {
  const every = often.minutes != null ? fmtDuration(often.minutes * 60_000) : ''
  if (often.kind === 'live' && often.minutes == null) return t(`${at}.often.liveOnly`)
  return t(`${at}.often.${often.kind}`, { every })
}

/** Where the setting that uses the service is edited. */
export function settingLink(use: OnlineUse): string {
  const { kind, id } = use.setting
  if (kind === 'device') return `/settings/devices?device=${encodeURIComponent(id)}`
  return `/settings/${kind === 'tariff' ? 'tariffs' : 'forecasts'}?entry=${encodeURIComponent(id)}`
}

/** The name of that setting, and what part of it uses the service. */
export function settingText(use: OnlineUse): string {
  const { kind, label, via } = use.setting
  const name = t(`${at}.setting.${kind}`, { name: label })
  return via ? t(`${at}.setting.via.${via === 'fallback' ? 'fallback' : 'other'}`, { name }) : name
}

export type ContactTone = 'up' | 'down' | 'off'

/** The last contact in words, and its tone. */
export function contactText(contact: OnlineContact | null, now: Date = new Date()): { text: string, tone: ContactTone } {
  if (!contact) return { text: t(`${at}.contact.never`), tone: 'off' }
  const when = fmtWhen(contact.at, now)
  if (contact.ok) return { text: t(`${at}.contact.ok`, { when }), tone: 'up' }
  if (contact.problem === 'unreachable' || contact.status == null) return { text: t(`${at}.contact.unreachable`, { when }), tone: 'down' }
  if (contact.status === 401 || contact.status === 403) return { text: t(`${at}.contact.denied`, { when, status: String(contact.status) }), tone: 'down' }
  return { text: t(`${at}.contact.refused`, { when, status: String(contact.status) }), tone: 'down' }
}
