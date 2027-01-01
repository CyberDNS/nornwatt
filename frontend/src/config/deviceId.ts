// The ID of a new device or entry, suggested from its name.
const SPECIAL: Record<string, string> = { ä: 'ae', ö: 'oe', ü: 'ue', ß: 'ss', æ: 'ae', ø: 'oe', å: 'aa', ł: 'l' }

/** *name* as an ID ("SMA Battery" → sma_battery) that is none of *used*; '' without a usable letter or digit. */
export function suggestId(name: string, used: string[]): string {
  const plain = name.toLowerCase().replace(/[äöüßæøåł]/g, c => SPECIAL[c]).normalize('NFD').replace(/[̀-ͯ]/g, '')
  let id = plain.replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '')
  if (!id) return ''
  if (!/^[a-z]/.test(id)) id = `device_${id}`
  for (let n = 1; ; n++) {
    const candidate = n === 1 ? id : `${id}_${n}`
    if (!used.includes(candidate)) return candidate
  }
}

/** What is wrong with *next* as the new id of device *current*, or null (the
 *  server also checks reserved names and stored data of other devices). */
export function idChangeProblem(next: string, current: string, used: string[]): 'pattern' | 'same' | 'used' | null {
  if (!/^[a-z][a-z0-9_]*$/.test(next)) return 'pattern'
  if (next === current) return 'same'
  if (used.includes(next)) return 'used'
  return null
}

// The kinds of stored data (GET /api/config/devices/{id}/data), in the order they are named.
const KIND_ORDER = ['history', 'learned', 'savings', 'battery_costs', 'execution', 'car_plans', 'sessions', 'self_tests', 'alerts']

/** *kinds* in the order they are named, unknown ones left out. */
export function movedKinds(kinds: string[]): string[] {
  return KIND_ORDER.filter(k => kinds.includes(k))
}
