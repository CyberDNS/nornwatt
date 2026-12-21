// Cars and chargers: where they are, their charge plan and journeys.
import type { Charger, EvDayTypeTarget, EvPlan, Ok, Vehicle } from './types'
import { call, json } from './client'

const vehicle = (id: string) => `/api/vehicles/${encodeURIComponent(id)}`

export const fetchVehicles = () => call<Vehicle[]>('/api/vehicles')
export const fetchChargers = () => call<Charger[]>('/api/chargers')

export const fetchEvPlan = (id: string) => call<EvPlan>(`${vehicle(id)}/plan`)
export const saveEvWeeklyPlan = (id: string, weekly: unknown[]) =>
  call<Ok>(`${vehicle(id)}/plan`, json('PUT', { weekly }))
export const setEvDayOverride = (id: string, date: string, override: Record<string, unknown>) =>
  call<Ok>(`${vehicle(id)}/plan/${date}`, json('PUT', override))
export const clearEvDayOverride = (id: string, date: string) =>
  call<Ok>(`${vehicle(id)}/plan/${date}`, { method: 'DELETE' })
/** What the user enters for a car's journey (core/journeys.JourneyEntry), by its departure date. */
export const setEvJourney = (id: string, date: string, entry: Record<string, unknown>) =>
  call<Ok>(`${vehicle(id)}/journeys/${date}`, json('PUT', entry))
export const clearEvJourney = (id: string, date: string) =>
  call<Ok>(`${vehicle(id)}/journeys/${date}`, { method: 'DELETE' })
export const saveEvDayTypeTargets = (id: string, targets: EvDayTypeTarget[]) =>
  call<Ok>(`${vehicle(id)}/day_type_targets`, json('PUT', { targets }))

export const startForceCharge = (id: string, socPct: number) =>
  call<Ok>(`${vehicle(id)}/force_charge?target_soc_pct=${socPct}`, { method: 'POST' })
export const stopForceCharge = (id: string) => call<Ok>(`${vehicle(id)}/force_charge`, { method: 'DELETE' })
export const disableChargepoint = (id: string) => call<Ok>(`${vehicle(id)}/disable`, { method: 'POST' })
export const enableChargepoint = (id: string) => call<Ok>(`${vehicle(id)}/disable`, { method: 'DELETE' })

/** Put a car (or "guest") on a charger; "none" drops its selection. */
export const selectEvCharger = (vehicleId: string, chargerId: string) =>
  call<Ok>(`${vehicle(vehicleId)}/charger?charger_id=${encodeURIComponent(chargerId)}`, { method: 'PUT' })
/** How the guest car charges: "pv_only" or "instant". */
export const setGuestMode = (mode: string) =>
  call<Ok>(`/api/guest/mode?mode=${encodeURIComponent(mode)}`, { method: 'PUT' })
