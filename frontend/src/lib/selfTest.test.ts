import { describe, expect, it } from 'vitest'
import type { SelfTestInfo, SelfTestRun, SelfTestStep } from './selfTest'
import { handOverNote, KIND_TEXT, RESULT_TITLES, STEP_TITLES } from './selfTest'

const step = (label: string, status: SelfTestStep['status']): SelfTestStep => ({
  key: label, label, status, reason: null, message: '', setpoint_w: null, target_w: 0, measured_w: null,
  latest_w: null, reaction_s: null, factor: null,
})
const run = (result: SelfTestRun['result'], steps: SelfTestStep[] = []): SelfTestRun => ({
  device_id: 'bat', kind: 'battery', started_at: '', finished_at: '', result, message: '', running: false, step: null, steps,
})
const info = (last: SelfTestRun | null, available = true): SelfTestInfo => ({
  device_id: 'bat', kind: 'battery', available, running: null, last, history: [],
})

describe('self-test texts', () => {
  it('note the last test at the hand-over', () => {
    expect(handOverNote(info(null))).toBe('This device has not been tested yet. A self-test shows whether it follows '
      + 'what Nornwatt sends before you hand it over.')
    expect(handOverNote(info(run('failed', [step('Charge', 'failed'), step('Hold', 'passed'), step('Discharge', 'failed')]))))
      .toBe('This device failed its last self-test (charge, discharge). Check its settings on the device page before handing it over.')
    expect(handOverNote(info(run('incomplete')))).toBe('The last self-test of this device did not test every command.')
    expect(handOverNote(info(run('passed')))).toBeNull()
    expect(handOverNote(info(null, false))).toBeNull()
  })

  it('name results, steps and what the test does', () => {
    expect(RESULT_TITLES.incomplete).toBe('Partly tested')
    expect(STEP_TITLES.running).toBe('Running…')
    expect(RESULT_TITLES.unknown).toBeUndefined()
    expect(KIND_TEXT.thermal_load).toBe('Switches the device on, then off again, up to 2 minutes each.')
  })
})
