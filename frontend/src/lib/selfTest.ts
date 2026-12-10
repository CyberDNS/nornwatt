// Device self-test (#218): labels and texts shared by the self-test panel and
// the hand-over confirmation of the Control panel.

export interface SelfTestStep {
  key: string
  label: string
  status: 'pending' | 'running' | 'passed' | 'failed' | 'not_tested'
  reason: string | null
  message: string
  setpoint_w: number | null
  target_w: number
  measured_w: number | null
  /** The newest reading (a running step). */
  latest_w: number | null
  reaction_s: number | null
  factor: number | null
}

export interface SelfTestRun {
  device_id: string
  kind: 'battery' | 'charger' | 'thermal_load'
  started_at: string
  finished_at: string | null
  result: 'passed' | 'failed' | 'incomplete' | 'stopped' | null
  message: string
  running: boolean
  step: string | null
  steps: SelfTestStep[]
}

export interface SelfTestInfo {
  device_id: string
  kind: SelfTestRun['kind'] | null
  available: boolean
  running: SelfTestRun | null
  last: SelfTestRun | null
  history: SelfTestRun[]
}

export const RESULT_TITLES: Record<string, string> = {
  passed: 'Passed',
  failed: 'Failed',
  incomplete: 'Partly tested',
  stopped: 'Stopped',
}

export const RESULT_PILLS: Record<string, string> = {
  passed: 'pill-ok',
  failed: 'pill-bad',
  incomplete: 'pill-warn',
  stopped: 'pill-off',
}

export const STEP_TITLES: Record<string, string> = {
  pending: 'Waiting',
  running: 'Running…',
  passed: 'Passed',
  failed: 'Failed',
  not_tested: 'Not tested',
}

export const STEP_CLASSES: Record<string, string> = {
  passed: 'ok',
  failed: 'bad',
  not_tested: 'muted',
}

/** What the test does, per kind of device. */
export const KIND_TEXT: Record<string, string> = {
  battery: 'Hold, then charge and discharge at up to 1 kW (within the battery\'s limits), up to 2 minutes each. '
    + 'Charging is skipped when the battery is full, discharging when it is empty or the house uses too little to take it.',
  charger: 'Needs a car plugged in: start at the minimum current, then a higher current, then stop. '
    + 'A car taking less than it is offered is no failure.',
  thermal_load: 'Switches the device on, then off again, up to 2 minutes each.',
}

/** A note for the hand-over confirmation: what the last test says, or that there is none. */
export function handOverNote(info: SelfTestInfo | null): string | null {
  if (!info?.available) return null
  const last = info.last
  if (!last) return 'This device has not been tested yet. A self-test shows whether it follows what Nornwatt sends before you hand it over.'
  if (last.result === 'failed') {
    const failed = last.steps.filter(s => s.status === 'failed').map(s => s.label.toLowerCase()).join(', ')
    return `This device failed its last self-test (${failed}). Check its settings on the device page before handing it over.`
  }
  if (last.result !== 'passed') return 'The last self-test of this device did not test every command.'
  return null
}
