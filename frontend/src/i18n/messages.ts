import type { Messages } from './pseudo'

/** One catalogue from its area files (each has its area as top-level key). */
export function mergeAreas(files: Record<string, Messages>): Messages {
  const out: Messages = {}
  for (const [path, area] of Object.entries(files)) {
    for (const [key, value] of Object.entries(area)) {
      if (key in out) throw new Error(`${path}: the area "${key}" is in another file too`)
      out[key] = value
    }
  }
  return out
}
