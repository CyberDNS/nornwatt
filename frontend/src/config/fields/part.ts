// Whether a setting belongs to the everyday or the expert part of a form.  An
// object with fields of both kinds is in both, each time with its own fields.
import type { ParamSpec } from '../../api'

export type Part = 'main' | 'expert'

export function inPart(spec: ParamSpec, part: Part): boolean {
  if (spec.advanced) return part === 'expert'
  if (spec.kind !== 'dict' || !spec.fields) return part === 'main'
  return Object.values(spec.fields).some(f => !f.hidden && !!f.advanced === (part === 'expert'))
}
