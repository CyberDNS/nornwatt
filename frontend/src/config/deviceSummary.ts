// The lines of the device page's closed cards: what is set, in a few words.
import type { ParamSpec, Specs } from '../api'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { fmtIn, fmtUpTo } from '../lib/format'
import { holds } from './fields/when'

type Values = Record<string, unknown>
const num = (v: unknown): number | null => (typeof v === 'number' ? v : null)
const join = (parts: (string | null | false | undefined)[]) => parts.filter(Boolean).join(' · ')
const kw = (v: unknown) => `${fmtUpTo(num(v))} kW`

/** One set value in words: the choice's name, yes/no, or the number with the unit of its label. */
function shown(spec: ParamSpec, value: unknown): string | null {
  if (typeof value === 'object' || value == null || value === '') return null
  const label = backendText(spec.label ?? '')
  if (typeof value === 'boolean') return value ? label : null
  if (spec.choice_labels?.[String(value)]) return backendText(spec.choice_labels[String(value)])
  if (typeof value !== 'number') return null
  const unit = /\(([^()]*)\)$/.exec(label)?.[1] ?? ''
  return `${label.replace(/ \([^()]*\)$/, '')} ${fmtUpTo(value)}${unit ? ` ${unit}` : ''}`
}

/** The everyday settings of *group* that are set. */
export function groupSummary(specs: Specs, values: Values, group: string): string {
  return join(Object.entries(specs)
    .filter(([, s]) => (s.group ?? '') === group && !s.advanced && !s.hidden)
    .map(([k, s]) => shown(s, values[k])))
}

/** What the device is: capacity and power of a battery, the limits of a cooler, … */
export function mainSummary(category: string, specs: Specs, p: Values, label: (id: string) => string): string {
  if (category === 'battery') {
    if (num(p.capacity_kwh) == null) return ''
    const inOut = p.max_charge_kw === p.max_discharge_kw
      ? t('settings.summary.power', { power: kw(p.max_charge_kw) })
      : t('settings.summary.chargeDischarge', { charge: kw(p.max_charge_kw), discharge: kw(p.max_discharge_kw) })
    return join([`${fmtUpTo(num(p.capacity_kwh))} kWh`, inOut, `${fmtUpTo(num(p.min_soc_pct) ?? 0)}–${fmtUpTo(num(p.max_soc_pct) ?? 100)} %`])
  }
  if (category === 'vehicle') {
    return join([num(p.capacity_kwh) != null && `${fmtUpTo(num(p.capacity_kwh))} kWh`,
      num(p.max_charge_kw) != null && t('settings.summary.power', { power: kw(p.max_charge_kw) }),
      t('settings.summary.chargedTo', { pct: fmtUpTo(num(p.charge_limit_soc_pct) ?? 100) })])
  }
  if (category === 'charger') {
    return join([`${fmtUpTo(num(p.min_power_kw) ?? 1.38)}–${kw(num(p.max_power_kw) ?? 11)}`, p.default_vehicle ? label(String(p.default_vehicle)) : null])
  }
  if (category === 'thermal_load' && num(p.bottom_threshold) != null && num(p.top_threshold) != null) {
    const unit = String(p.unit ?? '°C')
    return `${fmtIn(num(p.bottom_threshold), unit)} – ${fmtIn(num(p.top_threshold), unit)}`
  }
  return groupSummary(specs, p, '')
}

/** How many expert settings of *specs* are set. */
export function expertSet(specs: Specs | undefined, values: Values | undefined): number {
  return Object.entries(specs ?? {}).reduce((n, [k, s]) => {
    if (s.hidden || !holds(values?.[k])) return n
    if (s.advanced) return n + 1
    return s.kind === 'dict' && s.fields ? n + expertSet(s.fields, values?.[k] as Values) : n
  }, 0)
}
