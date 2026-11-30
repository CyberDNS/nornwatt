<script setup lang="ts">
// Where the energy of a period came from and where it went: the sources on
// the left (solar, the grid per tariff), the batteries in the middle, what
// used it on the right.  The width of a band is its energy.
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { series } from '../lib/chartTheme'
import { fmt } from '../lib/format'

export interface FlowNode { id: string, label: string, kind: 'source' | 'storage' | 'sink' }
export interface Flow { source: string, target: string, kwh: number }

const props = defineProps<{ nodes: FlowNode[], flows: Flow[] }>()

const el = ref<HTMLElement | null>(null)
const width = ref(640)
let ro: ResizeObserver | undefined
onMounted(() => {
  if (!el.value) return
  width.value = el.value.clientWidth || 640
  ro = new ResizeObserver(() => { width.value = el.value?.clientWidth || width.value })
  ro.observe(el.value)
})
onUnmounted(() => ro?.disconnect())

const BAR = 10
const GAP = 18
const TOP = 18
const kwh = (v: number) => `${fmt(v, v < 10 ? 2 : 1)} kWh`

function color(id: string, gridIndex: number): string {
  const c = series()
  if (id.startsWith('grid:')) return gridIndex > 0 ? c.importAlt : c.import
  return ({ solar: c.solar, battery: c.battery, household: c.home, heating_cooling: c.heating, mobility: c.car, export: c.export } as Record<string, string>)[id] ?? c.neutral
}

interface Box { id: string, label: string, kind: string, value: number, x: number, y: number, h: number, color: string }

const layout = computed(() => {
  const flows = props.flows.filter(f => f.kwh > 0)
  const into = (id: string) => flows.filter(f => f.target === id).reduce((a, f) => a + f.kwh, 0)
  const out = (id: string) => flows.filter(f => f.source === id).reduce((a, f) => a + f.kwh, 0)
  // The server lists the nodes in a fixed order, so each keeps its place from period to period.
  const sources = props.nodes.filter(n => n.kind === 'source')
  const sinks = props.nodes.filter(n => n.kind === 'sink')
  const storage = props.nodes.filter(n => n.kind === 'storage')
  const grids = sources.filter(n => n.id.startsWith('grid:')).map(n => n.id)

  const value = (n: FlowNode) => (n.kind === 'source' ? out(n.id) : n.kind === 'sink' ? into(n.id) : Math.max(into(n.id), out(n.id)))
  const total = (list: FlowNode[]) => list.reduce((a, n) => a + value(n), 0)
  const rows = Math.max(sources.length, sinks.length, 1)
  const height = Math.max(220, Math.min(340, 120 + rows * 55))
  const most = Math.max(total(sources), total(sinks), 1e-6)
  const scale = (height - TOP - GAP * (rows - 1)) / most

  const boxes = new Map<string, Box>()
  const column = (list: FlowNode[], x: number) => {
    let y = TOP
    for (const n of list) {
      const h = Math.max(value(n) * scale, 2)
      boxes.set(n.id, { id: n.id, label: n.label, kind: n.kind, value: value(n), x, y, h, color: color(n.id, grids.indexOf(n.id)) })
      y += h + GAP
    }
  }
  column(sources, 0)
  column(sinks, width.value - BAR)
  // The batteries sit in the middle, at the bottom: the direct flows pass above.
  for (const n of storage) {
    const h = Math.max(value(n) * scale, 2)
    boxes.set(n.id, { id: n.id, label: n.label, kind: n.kind, value: value(n), x: (width.value - BAR) / 2, y: height - h, h, color: color(n.id, 0) })
  }

  // Each band leaves its source and enters its target in the order of the
  // nodes on the other side, so bands cross as little as possible.
  const rank = (id: string) => {
    const b = boxes.get(id)
    return b ? (b.kind === 'storage' ? 1e6 : b.y) : 0
  }
  const offOut = new Map<string, number>()
  const offIn = new Map<string, number>()
  const bands = flows.filter(f => boxes.has(f.source) && boxes.has(f.target))
  const ends = new Map<Flow, { y0: number, y1: number }>()
  for (const f of [...bands].sort((a, b) => rank(a.source) - rank(b.source) || rank(a.target) - rank(b.target))) {
    const s = boxes.get(f.source)!
    const o = offOut.get(f.source) ?? 0
    ends.set(f, { y0: s.y + o, y1: 0 })
    offOut.set(f.source, o + f.kwh * scale)
  }
  for (const f of [...bands].sort((a, b) => rank(a.target) - rank(b.target) || rank(a.source) - rank(b.source))) {
    const t = boxes.get(f.target)!
    const o = offIn.get(f.target) ?? 0
    ends.get(f)!.y1 = t.y + o
    offIn.set(f.target, o + f.kwh * scale)
  }
  const links = bands.map((f) => {
    const s = boxes.get(f.source)!, t = boxes.get(f.target)!
    const w = Math.max(f.kwh * scale, 1)
    const { y0, y1 } = ends.get(f)!
    const x0 = s.x + BAR, x1 = t.x
    const mid = (x0 + x1) / 2
    return {
      key: `${f.source}>${f.target}`, color: s.color, kwh: f.kwh, from: s.label, to: t.label,
      d: `M${x0},${y0} C${mid},${y0} ${mid},${y1} ${x1},${y1} L${x1},${y1 + w} C${mid},${y1 + w} ${mid},${y0 + w} ${x0},${y0 + w} Z`,
    }
  })
  return { height, boxes: [...boxes.values()], links }
})

const labelX = (b: Box) => (b.kind === 'source' ? b.x + BAR + 7 : b.kind === 'sink' ? b.x - 7 : b.x + BAR / 2)
const anchor = (b: Box) => (b.kind === 'source' ? 'start' : b.kind === 'sink' ? 'end' : 'middle')
const summary = computed(() => layout.value.links.map(l => `${l.from} to ${l.to}: ${kwh(l.kwh)}`).join('; '))
</script>

<template>
  <div ref="el" class="sankey" data-testid="energy-sankey">
    <svg :width="width" :height="layout.height" :viewBox="`0 0 ${width} ${layout.height}`" role="img" :aria-label="`Energy flows. ${summary}`">
      <path v-for="l in layout.links" :key="l.key" :d="l.d" :fill="l.color" class="band">
        <title>{{ l.from }} → {{ l.to }}: {{ kwh(l.kwh) }}</title>
      </path>
      <g v-for="b in layout.boxes" :key="b.id">
        <rect :x="b.x" :y="b.y" :width="BAR" :height="b.h" :fill="b.color" rx="2" />
        <text
          :x="labelX(b)" :y="b.kind === 'storage' ? b.y - 7 : b.y + b.h / 2"
          :text-anchor="anchor(b)" :dominant-baseline="b.kind === 'storage' ? 'auto' : 'middle'" class="node-label"
        >
          <tspan class="node-name">{{ b.label }}</tspan>
          <tspan dx="6" class="node-value">{{ kwh(b.value) }}</tspan>
        </text>
      </g>
    </svg>
  </div>
</template>

<style scoped>
.sankey { width: 100%; overflow: hidden; }
.band { opacity: .38; transition: opacity .12s; }
.band:hover { opacity: .7; }
.node-label { font-size: 12px; paint-order: stroke; stroke: var(--card); stroke-width: 3px; stroke-linejoin: round; }
.node-name { fill: var(--foreground); font-weight: 600; }
.node-value { fill: var(--muted-foreground); font-variant-numeric: tabular-nums; }
</style>
