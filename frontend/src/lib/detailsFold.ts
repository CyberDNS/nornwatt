// Which Details folds are open in this browser (components/DetailsFold):
// remembered per fold, never a setting of the installation.
const KEY = 'nornwatt.details'

function read(): Record<string, boolean> {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? '{}')
    return v && typeof v === 'object' ? v : {}
  } catch {
    return {}
  }
}

export function detailsOpen(id: string): boolean {
  return read()[id] === true
}

export function setDetailsOpen(id: string, open: boolean): void {
  const all = read()
  if (open) all[id] = true
  else delete all[id]
  try { localStorage.setItem(KEY, JSON.stringify(all)) } catch { /* storage blocked */ }
}
