// The plan and what each controllable device is planned to do.
import type { ControllableResponse, Ok, Plan } from './types'
import { call } from './client'

export const fetchPlan = () => call<Plan>('/api/plan')
export const fetchControllable = () => call<ControllableResponse>('/api/controllable')
export const triggerPlanRefresh = () => call<Ok>('/api/plan/refresh', { method: 'POST' })
export const setLedgerBasis = (deviceId: string, basis: number) =>
  call<Ok>(`/api/ledger/set_basis?device_id=${encodeURIComponent(deviceId)}&cost_basis_eur_per_kwh=${basis}`, { method: 'POST' })
