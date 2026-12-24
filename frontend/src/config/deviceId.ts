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
