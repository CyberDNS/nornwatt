// The configuration editor (Settings): schemas, config.yaml, secrets, and a
// device's observe switch and self-test.  Calls that change something report
// validation problems as a list (configCall).
import type { SelfTestInfo } from '../lib/selfTest'
import type { ConfigEntity, ConfigFile, ConfigKind, ConfigSchema, ConfigState, ControlMode, DashboardSync, EnergyDashboard, SensorCheck } from './types'
import { call, configCall, json } from './client'

export const fetchConfigSchema = () => call<ConfigSchema>('/api/config/schema')
export const fetchConfigFile = () => call<ConfigFile>('/api/config/file')
export const fetchConfigEntities = () => call<ConfigEntity[]>('/api/config/entities')
export const fetchEnergyDashboard = () => call<EnergyDashboard>('/api/config/energy_dashboard')
export const syncEnergyDashboard = () => configCall<DashboardSync>('/api/config/energy_dashboard/sync', { method: 'POST' })
/** Adds several tariffs and devices at once: all of them, or none. */
export const postConfigSetup = (body: { tariffs: unknown[], devices: unknown[], revision?: string }) =>
  configCall<SaveResult>('/api/config/setup', json('POST', body))
export const fetchSensorCheck = (entity: string) => call<SensorCheck>(`/api/config/sensor?entity=${encodeURIComponent(entity)}`)
/** Where Home Assistant can send a notification. */
export interface NotifyTarget { value: string, label: string, kind: 'action' | 'entity' }
export const fetchNotifyTargets = () => call<NotifyTarget[]>('/api/config/notify_targets')
/** Small and cheap: whether config.yaml on disk differs from what is running. */
export const fetchConfigState = () => call<ConfigState>('/api/config/state')

export const validateConfigChange = (kind: ConfigKind, id: string, value: unknown, create: boolean) =>
  configCall('/api/config/validate', json('POST', { kind, id, value, create }))
/** What a saved change answers: `restart_required` names the settings that need a restart. */
export interface SaveResult { revision?: string, restart_required?: string[] }
export const saveConfigChange = (kind: ConfigKind, id: string, value: unknown, revision: string | null | undefined, create?: boolean) =>
  configCall<SaveResult>(`/api/config/${kind === 'section' ? 'sections' : kind}/${encodeURIComponent(id)}`,
    json('PUT', { value, revision, create }))
export const deleteConfigEntry = (kind: ConfigKind, id: string, revision: string) =>
  configCall(`/api/config/${kind}/${encodeURIComponent(id)}?revision=${encodeURIComponent(revision)}`,
    { method: 'DELETE' })
export const setConfigSecret = (name: string, value: string) =>
  configCall(`/api/config/secrets/${encodeURIComponent(name)}`, json('PUT', { value }))
export const deleteConfigSecret = (name: string) =>
  configCall(`/api/config/secrets/${encodeURIComponent(name)}`, { method: 'DELETE' })
export const reloadConfig = () => configCall('/api/config/reload', { method: 'POST' })
/** Observe mode (#134): written to config.yaml and applied at once. */
export const setDeviceControl = (id: string, control: ControlMode) =>
  configCall(`/api/config/devices/${encodeURIComponent(id)}/control`, json('PUT', { control }))

// config.yaml as text (the editor of last resort, also when it is not valid YAML).
export const fetchConfigText = () => configCall<{ text: string, revision: string }>('/api/config/text')
export const saveConfigText = (text: string, revision: string | null) =>
  configCall<{ revision: string, problems?: string[], applied?: boolean }>('/api/config/text', json('PUT', { text, revision }))

// Device self-test (#218): the running test and the last results; start
// (switchOk: a switch / thermal load may be switched on and off) and stop.
const selfTest = (id: string) => `/api/devices/${encodeURIComponent(id)}/self-test`
export const fetchSelfTest = (id: string) => call<SelfTestInfo>(selfTest(id))
export const startSelfTest = (id: string, switchOk = false) => configCall(selfTest(id), json('POST', { switch_ok: switchOk }))
export const stopSelfTest = (id: string) => configCall(selfTest(id), { method: 'DELETE' })

// A device's id (core/device_ids): what is stored for it, "Change ID" (its
// data moves along), and the question when an id changed outside the UI.
export interface DeviceData { device_id: string, kinds: string[], home_assistant: string }
export const fetchDeviceData = (id: string) => call<DeviceData>(`/api/config/devices/${encodeURIComponent(id)}/data`)
export const renameDevice = (id: string, newId: string, revision?: string | null) =>
  configCall<{ device_id: string, revision: string }>(`/api/config/devices/${encodeURIComponent(id)}/rename`,
    json('POST', { new_id: newId, revision }))
export interface IdCandidate { id: string, label: string, type: string | null, clear: boolean }
export interface IdQuestion { device_id: string, label: string, category: string | null, candidates: IdCandidate[], suggested: string | null }
export const fetchIdChanges = () => call<{ questions: IdQuestion[] }>('/api/config/id_changes')
export const answerIdChange = (id: string, answer: 'move' | 'new', oldId?: string | null) =>
  configCall<{ moved: boolean }>(`/api/config/id_changes/${encodeURIComponent(id)}`, json('POST', { answer, old_id: oldId }))
