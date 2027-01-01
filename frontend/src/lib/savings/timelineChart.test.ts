import type { SavingsTimelineResponse } from '../../api'
import { describe, expect, it } from 'vitest'
import { changeBars } from './index'
import {
  drawnSeries, nowSide, padded, savedRange, savedWait, timelineLayout, timelineRows, timelineShape, timelineTraces, wholeSpan,
} from './timelineChart'

const at = (day: number, h: number) => new Date(2026, 11, day, h).toISOString()
const COLOURS = { saving: '#0a0', import: '#a00', neutral: '#888' }
const colourOf = (id: string, group: string) => `${group}:${id}`

function timeline(over: Partial<SavingsTimelineResponse> = {}): SavingsTimelineResponse {
  return {
    start: at(1, 0), now: at(2, 12), days: 2, step_minutes: 60,
    t: [at(1, 0), at(1, 12), at(2, 0), at(2, 12)], saved: [0, 0.5, 1, -0.2],
    price: [0.2, 0.3, 0.25, 0.3], plan: { t: [at(2, 13), at(3, 0)], price: [0.31, null] },
    lanes: [
      { kind: 'batteries', open: [0, 0.1, 0.2, 0], series: [{ id: 'batteries', label: 'Storage', open: [0, 0.1, 0.2, 0], kwh: [0, 1, 2, 0] }] },
      { kind: 'car', open: [0, 0, 0.4, 0.4], series: [
        { id: 'car_a', label: 'Car A', open: [0, 0, 0.4, 0.3], kwh: [0, 0, 4, 3] },
        { id: 'car_b', label: 'Car B', open: [0, 0, 0, 0.1], kwh: [0, 0, 0, 1] },
      ] },
    ],
    ...over,
  }
}

describe('the savings timeline chart', () => {
  it('spans from the start of the window to the end of the plan', () => {
    expect(wholeSpan(timeline())).toBe(48 * 3_600_000)
    expect(wholeSpan(timeline({ plan: { t: [], price: [] } }))).toBe(36 * 3_600_000)
    expect(wholeSpan(null)).toBe(0)
  })

  it('has a lane for the saved line, the change bars and each kind held', () => {
    const d = timeline()
    expect(timelineRows(d, true, false, false).map(r => r.key)).toEqual(['saved', 'change', 'batteries', 'car'])
    expect(timelineRows(d, true, true, false)[1].title).toBe('Change per hour')
    expect(timelineRows(d, false, false, false).map(r => r.key)).toEqual(['saved', 'batteries', 'car'])
  })

  it("gives the cars' lane room for their names on a narrow screen", () => {
    const d = timeline()
    const wide = timelineRows(d, false, false, false)
    const narrow = timelineRows(d, false, false, true)
    expect(narrow[2].px - wide[2].px).toBe(18)
    expect(narrow[1].px).toBe(wide[1].px)
    // The title row stays where the lane starts; the plot area begins below the names.
    const shape = timelineShape(narrow)
    expect(shape.lanes[2][1]).toBeLessThan(shape.tops[2])
    expect(shape.lanes[1][1]).toBe(shape.tops[1])
  })

  it('names the batteries together and each car, in its own colour', () => {
    const d = timeline()
    expect(drawnSeries(d.lanes[0], colourOf)).toMatchObject([{ label: 'Batteries', colour: 'battery:batteries' }])
    expect(drawnSeries(d.lanes[1], colourOf).map(x => [x.label, x.colour])).toEqual([['Car A', 'car:car_a'], ['Car B', 'car:car_b']])
  })

  it('draws bars, the saved line above and below zero, a total and a line per series, and the price', () => {
    const d = timeline()
    const bars = changeBars(d.t, d.saved, [], [], false)
    const rows = timelineRows(d, bars.length > 0, false, false)
    const traces = timelineTraces(d, rows, bars, false, COLOURS, colourOf)
    expect(traces.filter(t => t.type === 'bar')).toHaveLength(1)
    const saved = traces.filter(t => t.name === 'Saved')
    expect(saved.map(t => (t.line as { color: string }).color)).toEqual(['#0a0', '#a00'])
    // Per lane: the total behind, then its series; the lanes follow the bars' axis.
    expect(traces.filter(t => t.yaxis === 'y3').map(t => t.name)).toEqual(['Held for later: batteries (total)', 'Batteries'])
    expect(traces.filter(t => t.yaxis === 'y4').map(t => t.name)).toEqual(['Held for later: cars (total)', 'Car A', 'Car B'])
    const price = traces.at(-1)!
    expect(price.yaxis).toBe('y5')
    expect(price.y).toEqual([20, 30, 25, 30, 31, null])
    expect((price.hovertext as string[])[0]).toBe('Price 20.0 ct/kWh')
  })

  it('keeps the axis with a line at zero when nothing was saved', () => {
    const d = timeline({ saved: [0, 0, 0, 0], lanes: [] })
    const traces = timelineTraces(d, timelineRows(d, false, false, false), [], false, COLOURS, colourOf)
    expect(traces.filter(t => t.name === 'Saved')).toHaveLength(1)
    expect(traces[0].y).toEqual([0, 0, 0, 0])
  })

  it('marks now with the saved figure and what each lane holds', () => {
    const d = timeline()
    const rows = timelineRows(d, false, false, false)
    const layout = timelineLayout(d, rows, timelineShape(rows), [], COLOURS, false) as {
      shapes: unknown[], annotations: { text: string, font: { color?: string } }[], xaxis: { anchor: string }
    }
    expect(layout.shapes).toHaveLength(1)
    expect(layout.annotations).toHaveLength(3)
    expect(layout.annotations[0].text).toBe('<b>−0.20 €</b>')
    expect(layout.annotations[0].font.color).toBe('#a00')
    expect(layout.xaxis.anchor).toBe('y4')   // the times stand below the price strip
    expect(nowSide(d)).toBe('left')           // now is at 3/4 of the window
    expect(nowSide(timeline({ t: [at(1, 0), at(1, 6)], saved: [0, 0] }))).toBe('right')
  })

  it('pads a small lane around zero', () => {
    expect(padded([0, 0])).toEqual([-1, 1])
    expect(padded([0, 1])).toEqual([-0.15, 1.15])
    expect(padded([-2, 2])[0]).toBeCloseTo(-2.6)
  })
})

describe('the savings timeline before anything is measured', () => {
  const rowsOf = (d: SavingsTimelineResponse) => timelineRows(d, false, false, false)
  it('draws no saved line and says since when it measures', () => {
    const d = timeline({ state: 'measuring', since: at(1, 12), saved: [0, 0, 0, 0] })
    const rows = rowsOf(d)
    const traces = timelineTraces(d, rows, [], false, COLOURS, colourOf)
    expect(traces.filter(x => x.yaxis === 'y').every(x => (x.line as { width: number }).width === 0)).toBe(true)
    const layout = timelineLayout(d, rows, timelineShape(rows), [], COLOURS, false) as Record<string, any>
    const words = layout.annotations.map((a: { text: string }) => a.text)
    expect(words.some((w: string) => w.startsWith('Measuring since'))).toBe(true)
    expect(layout.annotations.some((a: { yref: string }) => a.yref === 'y')).toBe(false)   // no amount at now
    expect(layout.yaxis.showticklabels).toBe(false)
  })
  it('says nothing is measured without a slot in the range', () => {
    expect(savedWait(timeline({ state: 'not_measured', since: null }))).toBe('Not measured yet')
    expect(savedWait(timeline({ state: 'measured' }))).toBeNull()
    expect(savedWait(timeline())).toBeNull()
  })
  it('never shows the same money twice on the axis of a flat measured line', () => {
    expect(savedRange([0, 0, 0])).toEqual([-0.1, 0.1])
    expect(savedRange([0, 0.19])).toEqual([expect.closeTo(-0.005), expect.closeTo(0.195)])
    expect(savedRange([0, 0.2])).toBeUndefined()
    const d = timeline({ state: 'measured', saved: [0, 0, 0, 0] })
    const rows = rowsOf(d)
    const layout = timelineLayout(d, rows, timelineShape(rows), [], COLOURS, false) as Record<string, any>
    expect(layout.yaxis.range).toEqual([-0.1, 0.1])
  })
})

describe('the held lanes and the amount axes', () => {
  const build = (d: SavingsTimelineResponse) => {
    const rows = timelineRows(d, false, false, false)
    const layout = timelineLayout(d, rows, timelineShape(rows), [], COLOURS, false) as Record<string, any>
    return { rows, layout, traces: timelineTraces(d, rows, [], false, COLOURS, colourOf) }
  }
  it('draws no held lane, line or label while nothing is measured', () => {
    const { rows, layout, traces } = build(timeline({ state: 'not_measured', since: null, saved: [0, 0, 0, 0] }))
    expect(rows.map(r => r.key)).toEqual(['saved'])
    expect(traces.filter(x => x.yaxis === 'y2').length).toBe(1)   // the price strip only
    expect(layout.annotations.some((a: { text: string }) => a.text.includes('0.00'))).toBe(false)
  })
  it('keeps the held lanes while measuring and once measured', () => {
    expect(timelineRows(timeline({ state: 'measuring', since: at(1, 12) }), false, false, false).map(r => r.key))
      .toEqual(['saved', 'batteries', 'car'])
    expect(timelineRows(timeline({ state: 'measured' }), false, false, false).map(r => r.key))
      .toEqual(['saved', 'batteries', 'car'])
  })
  it('puts the unit in the tick labels, not in a turned axis title', () => {
    const { layout } = build(timeline({ state: 'measured' }))
    for (const k of ['yaxis', 'yaxis2', 'yaxis3', 'yaxis4']) {
      expect(layout[k].title).toBeUndefined()
      expect(layout[k].ticksuffix).toMatch(/\S$/)
    }
  })
  it('gives a lane that stays at zero no scale, a moving one its ticks', () => {
    const flat = build(timeline({ state: 'measured', lanes: [
      { kind: 'batteries', open: [0, 0, 0, 0], series: [{ id: 'batteries', label: 'Storage', open: [0, 0, 0, 0], kwh: [0, 0, 0, 0] }] },
    ] }))
    expect(flat.layout.yaxis2.showticklabels).toBe(false)
    const moving = build(timeline({ state: 'measured' }))
    expect(moving.layout.yaxis2.showticklabels).toBeUndefined()
  })
  it('draws no lane value before the profile\'s first slot', () => {
    const d = timeline({ state: 'measuring', since: at(1, 12), saved: [0, 0, 0, 0] })
    const { traces } = build(d)
    const lanes = traces.filter(x => x.yaxis === 'y2' || x.yaxis === 'y3')
    expect(lanes.length).toBeGreaterThan(0)
    for (const tr of lanes.filter(x => x.hoverinfo !== 'skip' || x.fill)) {
      const ys = tr.y as (number | null)[]
      expect(ys[0]).toBeNull()        // the window-start anchor
      expect(ys[1]).not.toBeNull()    // the first slot itself
    }
  })
  it('gives a lane of small amounts distinct ticks that agree with its figure', () => {
    expect(padded([0, -0.006])).toEqual([expect.closeTo(-0.103), expect.closeTo(0.097)])
    expect(padded([0, 0])).toEqual([-1, 1])
    const d = timeline({ state: 'measured', lanes: [
      { kind: 'batteries', open: [0, 0, -0.006, -0.006], series: [{ id: 'batteries', label: 'Storage', open: [0, 0, -0.006, -0.006], kwh: [0, 0, 0, 0] }] },
    ] })
    const { layout } = build(d)
    expect(layout.yaxis2.range[1] - layout.yaxis2.range[0]).toBeLessThan(0.5)
  })
})
