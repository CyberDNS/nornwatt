// Settings → Online services (core/online_services.py): the online services
// the running configuration contacts, and what each setting sends them.
import { call } from './client'

export interface OnlineContact {
  at: string
  ok: boolean
  /** `unreachable`: no answer; `refused`: an error answer (with its HTTP status). */
  problem: 'unreachable' | 'refused' | null
  status: number | null
}

export interface OnlineUse {
  purpose: string
  setting: { kind: 'tariff' | 'forecast' | 'device', id: string, label: string, via: string | null }
  /** What is sent: *what* names it, *values* are the values as sent (never a secret). */
  sends: { what: string, values: Record<string, string> }[]
  often: { kind: 'every' | 'every_plane' | 'prices' | 'live' | 'while_bridge_down', minutes: number | null }
}

export interface OnlineService {
  id: string
  name: string
  url: string
  last_contact: OnlineContact | null
  uses: OnlineUse[]
}

export const fetchOnlineServices = () => call<{ services: OnlineService[] }>('/api/online-services')
