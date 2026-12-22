// Naming of list items in the config UI: what one item is called ("period"
// → "+ Add period", "Remove period") and the title of an item's card.

import type { ParamSpec, Specs } from '../../api'
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
import { withCurrency } from '../../lib/money'
=======
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { monthName } from './monthDay'
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe

type Spec = ParamSpec | null | undefined

// What one item of the list / map `spec` is called: spec.item_label, else the
// field label in the singular ("Roof planes" → "roof plane"), else `fallback`
// (default: "item").
export function itemLabelOf(spec: Spec, fallback?: string): string {
  if (typeof spec?.item_label === 'string' && spec.item_label) return backendText(spec.item_label)
  fallback ??= t('settings.list.item')
  const label = backendText(spec?.label).trim()
  if (!label || /[(\d]/.test(label)) return fallback
  const lower = label.charAt(0).toLowerCase() + label.slice(1)
  return lower.endsWith('s') && !lower.endsWith('ss') ? lower.slice(0, -1) : lower
}

// "period" → "Period".
export const capitalize = (s: string): string => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s)

// The title of item `value` (number `index`, 0-based) of a list of records
// whose item spec is `itemSpec`: its summary template filled in, else the
// value of a `name` field; empty when nothing is filled in yet.
export function summaryOf(itemSpec: Spec, value: unknown): string {
  const v = (value && typeof value === 'object' ? value : {}) as Record<string, unknown>
  const template = typeof itemSpec?.summary === 'string' ? withCurrency(itemSpec.summary) : ''
  if (template) {
    const keys = [...template.matchAll(/\{(\w+)\}/g)].map(m => m[1])
    if (keys.some(k => v[k] == null || v[k] === '')) return v.name != null && v.name !== '' ? String(v.name) : ''
    return template.replace(/\{(\w+)\}/g, (_, k: string) => formatValue(itemSpec?.fields?.[k], v[k]))
  }
  return v.name != null && v.name !== '' ? String(v.name) : ''
}

// Whether a record has fields that hold other lists or mappings (edited row
// by row, not by one control such as the weekday toggles): such records get a
// card each instead of a table row (a table inside a table is unreadable).
export function hasNestedFields(fields: Specs | null | undefined): boolean {
  return Object.values(fields ?? {}).some(s => !s.widget
    && ((s.kind === 'list' && !!s.items) || (s.kind === 'dict' && !!(s.fields || s.values))))
}

// A value as text for a title: "11-01" of a month_day field → "1 Nov".
export function formatValue(spec: Spec, value: unknown): string {
  if (spec?.widget === 'month_day') {
    const m = /^(\d{1,2})-(\d{1,2})$/.exec(String(value))
    const month = m ? Number(m[1]) : 0
    if (m && month >= 1 && month <= 12) return t('settings.month.dayMonth', { day: Number(m[2]), month: monthName(month) })
  }
  return String(value)
}
