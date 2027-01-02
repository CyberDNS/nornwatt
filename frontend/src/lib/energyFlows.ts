// The energy flows of a period (/api/energy nodes and flows) laid out so
// nothing crosses: the batteries as two nodes, what came out of them with
// the sources and what went into them with the sinks (a Sankey of two
// columns), or the same as two 100 % bars, "came from" over "went to".
import { t } from '../i18n'

export interface FlowNode { id: string, label: string, kind: 'source' | 'storage' | 'sink' }
export interface Flow { source: string, target: string, kwh: number }

export const BATTERY_OUT = 'battery:out'
export const BATTERY_IN = 'battery:in'

/** The batteries as a source ("From the batteries") and as a sink ("Into
 *  the batteries"): every band goes from the left column to the right one.
 *  The sources keep their order with the batteries last; the sinks follow
 *  their sources, the export last. */
export function splitBattery(nodes: FlowNode[], flows: Flow[]): { nodes: FlowNode[], flows: Flow[] } {
  const storage = new Set(nodes.filter(n => n.kind === 'storage').map(n => n.id))
  const moved = flows.filter(f => f.kwh > 0).map(f => ({
    ...f,
    source: storage.has(f.source) ? BATTERY_OUT : f.source,
    target: storage.has(f.target) ? BATTERY_IN : f.target,
  }))
  const used = (id: string) => moved.some(f => f.source === id || f.target === id)
  const sources = nodes.filter(n => n.kind === 'source')
  const sinks = nodes.filter(n => n.kind === 'sink')
  const out: FlowNode[] = [...sources]
  if (used(BATTERY_OUT)) out.push({ id: BATTERY_OUT, label: t('savings.flows.fromBatteries'), kind: 'source' })
  const into: FlowNode[] = used(BATTERY_IN) ? [{ id: BATTERY_IN, label: t('savings.flows.intoBatteries'), kind: 'sink' }] : []
  // The sinks in the order of where their energy comes from (the mean place
  // of their sources), so bands cross each other as little as possible; the
  // export stays last.
  const place = new Map(out.filter(n => used(n.id)).map((n, i) => [n.id, i]))
  const centre = (id: string) => {
    const mine = moved.filter(f => f.target === id && place.has(f.source))
    const kwh = mine.reduce((a, f) => a + f.kwh, 0)
    return kwh > 0 ? mine.reduce((a, f) => a + place.get(f.source)! * f.kwh, 0) / kwh : Number.POSITIVE_INFINITY
  }
  const ranked = [...sinks.filter(n => n.id !== 'export'), ...into]
    .map((n, i) => ({ n, i, c: centre(n.id) }))
    .sort((a, b) => a.c - b.c || a.i - b.i)
    .map(x => x.n)
  out.push(...ranked, ...sinks.filter(n => n.id === 'export'))
  return { nodes: out.filter(n => used(n.id)), flows: moved }
}

/** Whether every band goes from a source to a sink (none crosses a column). */
export function twoColumns(nodes: FlowNode[], flows: Flow[]): boolean {
  const kind = new Map(nodes.map(n => [n.id, n.kind]))
  return flows.every(f => kind.get(f.source) === 'source' && kind.get(f.target) === 'sink')
}

export interface BarPart { id: string, label: string, kwh: number, share: number }

/** The two bars: what came from each source and what went to each sink,
 *  each part with its share of its bar (the batteries split as above). */
export function flowBars(nodes: FlowNode[], flows: Flow[]): { from: BarPart[], to: BarPart[], total: number } {
  const split = splitBattery(nodes, flows)
  const sum = (pick: (f: Flow) => string, id: string) => split.flows.filter(f => pick(f) === id).reduce((a, f) => a + f.kwh, 0)
  const parts = (kind: 'source' | 'sink', pick: (f: Flow) => string) => {
    const list = split.nodes.filter(n => n.kind === kind).map(n => ({ id: n.id, label: n.label, kwh: sum(pick, n.id), share: 0 }))
    const total = list.reduce((a, p) => a + p.kwh, 0)
    for (const p of list) p.share = total > 0 ? p.kwh / total : 0
    return list.filter(p => p.kwh > 0)
  }
  const from = parts('source', f => f.source)
  return { from, to: parts('sink', f => f.target), total: from.reduce((a, p) => a + p.kwh, 0) }
}

/** The colour of a node: its group's (chartColors() of lib/colors); the
 *  grid on a second tariff in its own colour of meaning. */
export function nodeColor(id: string, c: Record<string, string>, gridIndex = 0): string {
  if (id.startsWith('grid:')) return gridIndex > 0 ? c.importAlt : c.gridImport
  if (id === BATTERY_OUT || id === BATTERY_IN || id === 'battery') return c.battery
  return ({ solar: c.solar, household: c.home, heating_cooling: c.heating, mobility: c.car, appliance: c.appliance,
    export: c.gridExport } as Record<string, string>)[id] ?? c.neutral
}
