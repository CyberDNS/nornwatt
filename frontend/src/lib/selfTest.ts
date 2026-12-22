// Device self-test (#218): labels and texts shared by the self-test panel and
// the hand-over confirmation of the Control panel.  The step labels and the
// messages of a run come from the server (backendText).
import { t } from '../i18n'
import { backendText } from '../i18n/backend'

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
  get passed() { return t('devices.selfTest.result.passed') },
  get failed() { return t('devices.selfTest.result.failed') },
  get incomplete() { return t('devices.selfTest.result.incomplete') },
  get stopped() { return t('devices.selfTest.result.stopped') },
}

export const RESULT_PILLS: Record<string, string> = {
  passed: 'pill-ok',
  failed: 'pill-bad',
  incomplete: 'pill-warn',
  stopped: 'pill-off',
}

export const STEP_TITLES: Record<string, string> = {
  get pending() { return t('devices.selfTest.step.pending') },
  get running() { return t('devices.selfTest.step.running') },
  get passed() { return t('devices.selfTest.step.passed') },
  get failed() { return t('devices.selfTest.step.failed') },
  get not_tested() { return t('devices.selfTest.step.notTested') },
}

export const STEP_CLASSES: Record<string, string> = {
  passed: 'ok',
  failed: 'bad',
  not_tested: 'muted',
}

/** What the test does, per kind of device. */
export const KIND_TEXT: Record<string, string> = {
  get battery() { return t('devices.selfTest.kind.battery') },
  get charger() { return t('devices.selfTest.kind.charger') },
  get thermal_load() { return t('devices.selfTest.kind.thermalLoad') },
}

/** A note for the hand-over confirmation: what the last test says, or that there is none. */
export function handOverNote(info: SelfTestInfo | null): string | null {
  if (!info?.available) return null
  const last = info.last
  if (!last) return t('devices.selfTest.handOver.untested')
  if (last.result === 'failed') {
    const steps = last.steps.filter(s => s.status === 'failed').map(s => backendText(s.label).toLowerCase()).join(', ')
    return t('devices.selfTest.handOver.failed', { steps })
  }
  if (last.result !== 'passed') return t('devices.selfTest.handOver.incomplete')
  return null
}
