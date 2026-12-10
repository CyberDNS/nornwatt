import type { Flow, FlowNode } from './energyFlows'
import { describe, expect, it } from 'vitest'
import { BATTERY_IN, BATTERY_OUT, flowBars, splitBattery, twoColumns } from './energyFlows'

const NODES: FlowNode[] = [
  { id: 'solar', label: 'Solar', kind: 'source' },
  { id: 'grid:spot', label: 'Grid · Spot', kind: 'source' },
  { id: 'grid:hp', label: 'Grid · Heat pump', kind: 'source' },
  { id: 'battery', label: 'Batteries', kind: 'storage' },
  { id: 'household', label: 'Household', kind: 'sink' },
  { id: 'heating_cooling', label: 'Heating and cooling', kind: 'sink' },
  { id: 'export', label: 'To the grid', kind: 'sink' },
]
const FLOWS: Flow[] = [
  { source: 'solar', target: 'battery', kwh: 4 },
  { source: 'solar', target: 'export', kwh: 1 },
  { source: 'grid:hp', target: 'heating_cooling', kwh: 3 },
  { source: 'battery', target: 'household', kwh: 2 },
  { source: 'grid:spot', target: 'household', kwh: 0.5 },
]

describe('energy flows without crossing', () => {
  it('splits the batteries into a source and a sink, so every band goes left to right', () => {
    expect(twoColumns(NODES, FLOWS)).toBe(false)
    const { nodes, flows } = splitBattery(NODES, FLOWS)
    expect(twoColumns(nodes, flows)).toBe(true)
    expect(nodes.filter(n => n.kind === 'source').map(n => n.id)).toEqual(['solar', 'grid:spot', 'grid:hp', BATTERY_OUT])
    // The sinks follow their sources (household from the spot grid and the
    // batteries, heating from the heat pump's grid); the export stays last.
    expect(nodes.filter(n => n.kind === 'sink').map(n => n.id)).toEqual([BATTERY_IN, 'heating_cooling', 'household', 'export'])
    expect(flows.find(f => f.source === BATTERY_OUT)).toEqual({ source: BATTERY_OUT, target: 'household', kwh: 2 })
  })

  it('leaves out a battery node nothing flows through', () => {
    const { nodes } = splitBattery(NODES, FLOWS.filter(f => f.source !== 'battery'))
    expect(nodes.map(n => n.id)).not.toContain(BATTERY_OUT)
    expect(nodes.map(n => n.id)).toContain(BATTERY_IN)
  })

  it('makes two bars of 100 %: came from and went to', () => {
    const { from, to, total } = flowBars(NODES, FLOWS)
    expect(total).toBeCloseTo(10.5)
    expect(from.map(p => [p.id, p.kwh])).toEqual([['solar', 5], ['grid:spot', 0.5], ['grid:hp', 3], [BATTERY_OUT, 2]])
    expect(from.reduce((a, p) => a + p.share, 0)).toBeCloseTo(1)
    expect(to.reduce((a, p) => a + p.share, 0)).toBeCloseTo(1)
    expect(to.find(p => p.id === BATTERY_IN)?.kwh).toBe(4)
  })
})
