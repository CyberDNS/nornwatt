import { describe, expect, it } from 'vitest'
import type { CycleNow } from './cycle'
import { cycleMarks, cycleSlotText, cycleTimesText } from './cycle'
import { fmtTime } from './format'

const T = (hm: string) => `2026-12-19T${hm}:00+00:00`
const running: CycleNow = {
  on: true, since: T('06:30'), minutes: 55, until: T('09:00'),
  end: { p25: T('07:30'), p50: T('07:45'), p75: T('08:05') }, next_start: T('08:40'), run_min: null,
}
const h = (hm: string) => fmtTime(T(hm))

describe('cycle times', () => {
  it('say when a running device likely stops, the range and the next start', () => {
    expect(cycleTimesText(running))
      .toBe(`likely stops around ${h('07:45')} (${h('07:30')}–${h('08:05')}), next start around ${h('08:40')}`)
  })

  it('say when a paused device likely starts and how long it runs', () => {
    const paused: CycleNow = { ...running, on: false, next_start: null, run_min: 70 }
    expect(cycleTimesText(paused))
      .toBe(`likely starts around ${h('07:45')} (${h('07:30')}–${h('08:05')}), runs about 70 min`)
  })

  it('say "after" the window\'s end for a time the model does not place in it', () => {
    const late: CycleNow = { ...running, end: { p25: T('08:30'), p50: null, p75: null }, next_start: null }
    expect(cycleTimesText(late)).toBe(`likely runs until after ${h('09:00')}`)
    const open: CycleNow = { ...running, end: { p25: T('08:30'), p50: T('08:50'), p75: null }, next_start: null }
    expect(cycleTimesText(open)).toBe(`likely stops around ${h('08:50')} (${h('08:30')}–after ${h('09:00')})`)
  })

  it('name the cycle in the crosshair text of a slot', () => {
    expect(cycleSlotText(true, 0.72, 0.8)).toBe('on/off cycle: 72 % likely still running')
    expect(cycleSlotText(true, 0.2, 0.3)).toBe('on/off cycle: 70 % likely paused')
    expect(cycleSlotText(true, 0.1, 0.6)).toBe('on/off cycle: 60 % likely running again')
    expect(cycleSlotText(false, 0.5, 0.5)).toBe('on/off cycle: 50 % likely still paused')
    expect(cycleSlotText(false, 0.3, 0.7)).toBe('on/off cycle: 70 % likely running')
  })
})

describe('cycle marks', () => {
  it('tint the window and mark the likely stop with its range', () => {
    const { shapes, annotations } = cycleMarks(running, T('07:00'), 0.2, 0.6, '#eb6834')
    expect(shapes).toHaveLength(3)
    expect(shapes[0]).toMatchObject({ type: 'rect', y0: 0.2, y1: 0.6 })
    expect(shapes[2]).toMatchObject({ type: 'line', line: { dash: 'dash' } })
    expect(annotations.map(a => a.text)).toEqual([`likely stops ~${h('07:45')}`])
  })

  it('draw no marker without a median in the window, and nothing after the window', () => {
    const late: CycleNow = { ...running, end: { p25: null, p50: null, p75: null } }
    expect(cycleMarks(late, T('07:00'), 0, 1, '#000').annotations).toEqual([])
    expect(cycleMarks(running, T('09:30'), 0, 1, '#000').shapes).toEqual([])
  })
})
