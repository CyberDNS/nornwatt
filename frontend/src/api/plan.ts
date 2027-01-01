// The plan and what each controllable device is planned to do.
import type { ControllableResponse, Ok, Plan } from './types'
import { call } from './client'

export const fetchPlan = () => call<Plan>('/api/plan')
export const fetchControllable = () => call<ControllableResponse>('/api/controllable')
export const triggerPlanRefresh = () => call<Ok>('/api/plan/refresh', { method: 'POST' })
export const setLedgerBasis = (deviceId: string, basis: number) =>
  call<Ok>(`/api/ledger/set_basis?device_id=${encodeURIComponent(deviceId)}&cost_basis_per_kwh=${basis}`, { method: 'POST' })

/** One slot of one device in the control execution log (/api/execution). */
export interface ExecutionSlot {
  slot_start: string
  device_id: string
  seconds: number
  mode: string | null
  /** W, + = charge / consume: what the plan wanted, the setpoint sent, what was measured. */
  planned_w: number | null
  setpoint_w: number | null
  measured_w: number | null
  plan_created_at: string | null
  /** Only watched: the setpoint is what would have been sent. */
  observed: boolean
}
export interface ExecutionLog {
  start: string
  end: string
  slots: ExecutionSlot[]
}
/** Plan, setpoint and measured power per slot of *deviceIds* since *start* (at most 8 days). */
export const fetchExecution = (start: Date, deviceIds: string[]) => {
  const q = new URLSearchParams({ start: start.toISOString(), device_ids: deviceIds.join(',') })
  return call<ExecutionLog>(`/api/execution?${q}`)
}
