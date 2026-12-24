// The search over all settings: every page, every setting of a page, and
// every setting of each device, with the address that opens it.
import type { ConfigFile, ConfigSchema, Specs } from '../api'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { SETTINGS_PAGES } from '../settings'

export interface Hit {
  title: string
  /** Where it is: "SMA Battery · Costs". */
  where: string
  to: { path: string, query?: Record<string, string> }
  /** An expert setting: listed after the everyday ones. */
  expert?: boolean
  /** What is searched besides the title. */
  text: string
}

const plain = (s: string) => s.replace(/ \([^()]*\)$/, '')
/** The card of the device page a setting is on. */
export function sectionOf(spec: { group?: string, advanced?: boolean }, plugin: boolean): string {
  if (spec.advanced) return 'expert'
  const g = spec.group ?? ''
  if (plugin) return g === '' ? 'connection' : g === 'device' ? 'main' : g
  return g === '' ? 'main' : g
}

export function searchIndex(schema: ConfigSchema, file: ConfigFile): Hit[] {
  const out: Hit[] = []
  for (const p of SETTINGS_PAGES) {
    const path = `/settings/${p.id}`
    out.push({ title: p.title, where: '', to: { path }, text: p.description })
    for (const name of p.sections ?? []) {
      for (const [key, spec] of Object.entries(schema.sections.find(s => s.name === name)?.fields ?? {})) {
        if (spec.hidden || spec.legacy) continue
        out.push({ title: plain(backendText(spec.label ?? key)), where: p.title, to: { path, query: { field: key } },
          text: `${key} ${backendText(spec.description)}` })
      }
    }
  }
  for (const d of file.devices) {
    const category = schema.categories.find(c => c.category === d.category)
    const name = d.label || d.id
    const path = '/settings/devices'
    const main = t(`settings.device.section.main.${d.category}`)
    const title = (section: string) => (section === 'main' ? main : t(`settings.device.section.${section}`))
    out.push({ title: name, where: backendText(category?.title), to: { path, query: { device: d.id } }, text: d.id })
    const add = (specs: Specs | undefined, plugin: boolean) => {
      for (const [key, spec] of Object.entries(specs ?? {})) {
        if (spec.hidden || spec.legacy) continue
        const section = sectionOf(spec, plugin)
        out.push({ title: plain(backendText(spec.label ?? key)), where: `${name} · ${title(section)}`,
          to: { path, query: { device: d.id, section, field: key } }, text: `${key} ${backendText(spec.description)}`, expert: spec.advanced })
      }
    }
    const plugin = schema.plugins.find(p => p.type === d.type)
    for (const cap of [...(category?.required_capabilities ?? []), ...(category?.optional_capabilities ?? [])]) {
      if (cap === 'power_setpoint' || !plugin?.bindable?.includes(cap)) continue
      out.push({ title: backendText(schema.capabilities.find(c => c.capability === cap)?.title ?? cap), where: `${name} · ${title('sensors')}`,
        to: { path, query: { device: d.id, section: 'sensors', field: cap } }, text: cap })
    }
    add(category?.params, false)
    add(plugin?.settings, true)
  }
  return out
}

/** The entries with every word of *query*, those with it in the title first. */
export function search(index: Hit[], query: string, limit = 12): Hit[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return []
  const scored: [number, number, Hit][] = []
  index.forEach((h, i) => {
    const title = h.title.toLowerCase()
    const where = h.where.toLowerCase()
    if (!words.every(w => title.includes(w) || where.includes(w) || h.text.toLowerCase().includes(w))) return
    const inTitle = words.filter(w => title.includes(w)).length
    const elsewhere = words.filter(w => where.includes(w)).length
    scored.push([-(inTitle * 4 + elsewhere * 2 + (title.startsWith(words[0]) ? 1 : 0)) + (h.expert ? 3 : 0), i, h])
  })
  return scored.sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, limit).map(([, , h]) => h)
}
