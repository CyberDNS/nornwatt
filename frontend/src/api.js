import { profileQuery } from './lib/savingsProfile'

// The app root, so API calls work both directly (http://host:8088/) and behind
// Home Assistant ingress (https://ha-host/api/hassio_ingress/<token>/): the page
// itself is served at the root, so its own URL without file, query and hash is it.
const _apiBase = new URL('.', document.baseURI).href.replace(/\/$/, '')

async function call(url, options) {
  const res = await fetch(_apiBase + url, options)
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`)
  return res.json()
}

export const fetchStatus   = ()           => call('/api/status')
export const fetchVersion  = ()           => call('/api/version')
export const fetchAppearance = ()         => call('/api/appearance')
export const streamUrl     = _apiBase + '/api/stream'
export const fetchPlan     = ()           => call('/api/plan')
export const fetchForecast = ()           => call('/api/forecast')
// ids: device ids (default: batteries, meters and PV).  The server picks 5-minute
// or hourly buckets by the range.
export const fetchHistory  = (hours, ids = []) =>
  call(`/api/history?hours=${hours}` + (ids.length ? `&device_ids=${encodeURIComponent(ids.join(','))}` : ''))
// Where the energy of a period came from and went (default: today so far).
/** @param {Date} [start] @param {Date} [end] */
export const fetchEnergy = (start, end) => {
  const q = new URLSearchParams()
  if (start) q.set('start', start.toISOString())
  if (end) q.set('end', end.toISOString())
  return call('/api/energy' + (q.size ? `?${q}` : ''))
}
/** Energy per device since local midnight, or over the last *hours*. */
export const fetchDeviceEnergy = (hours = null) =>
  call('/api/devices/energy' + (hours != null ? `?hours=${hours}` : ''))
export const fetchLedger   = ()           => call('/api/ledger')
export const fetchAlerts   = (hours = 168) => call(`/api/alerts?hours=${hours}`)
export const fetchVehicles     = ()           => call('/api/vehicles')
export const fetchControllable = ()           => call('/api/controllable')
// One device on one time axis: measured, plan and outlook with their prices.
/** @param {string} id @param {'short' | 'mid' | 'long'} view */
export const fetchTimeline = (id, view) =>
  call(`/api/devices/${encodeURIComponent(id)}/timeline?view=${encodeURIComponent(view)}`)
export const fetchGroupTimeline = (ids, view) =>
  call(`/api/timeline/group?devices=${ids.map(encodeURIComponent).join(',')}&view=${encodeURIComponent(view)}`)
// The whole house on one time axis (the Home page).
/** @param {'short' | 'mid' | 'long'} view */
export const fetchHouseTimeline = (view) => call(`/api/timeline/house?view=${encodeURIComponent(view)}`)
export const fetchConfig   = ()           => call('/api/config')
// { summary: true }: status and model parameters only (no chart data);
// { deviceId }: only that device's models.
/** @param {{ summary?: boolean, deviceId?: string | null }} [opts] */
export const fetchLearned  = ({ summary = false, deviceId = null } = {}) => {
  const q = new URLSearchParams()
  if (summary) q.set('summary', 'true')
  if (deviceId != null) q.set('device_id', deviceId)
  return call(q.size ? `/api/learned?${q}` : '/api/learned')
}
// How well the forecasts the planner used worked, over the last *days* days.
export const fetchForecastAccuracy = (days) => call(`/api/forecast/accuracy?days=${days}`)
// The savings calls below are of the comparison profile chosen in this
// browser (lib/savingsProfile), the default one when none is.
const _profile = () => (profileQuery() ? `&${profileQuery()}` : '')
// Of the default profile: what `projected` (observe mode) is compared with.
export const fetchSavings  = (hours)      => call(`/api/savings?hours=${hours}`)
// The last *days* local calendar days, today included.
export const fetchSavingsDays = (days)   => call(`/api/savings?days=${days}${_profile()}`)
// The savings timeline (server: _savings_timeline); *groups*: ids, or all.
/** @param {number} days @param {string[] | null} [groups] */
export const fetchSavingsTimeline = (days, groups = null) =>
  call(`/api/savings/timeline?days=${days}${groups ? `&groups=${encodeURIComponent(groups.join(','))}` : ''}${_profile()}`)
// What each built-in level brought (independent of the profile shown).
export const fetchSavingsLevels = (days) => call(`/api/savings/levels?days=${days}`)
// The comparison profiles; creating one, deleting one (a user profile).
export const fetchSavingsProfiles = () => call('/api/savings/profiles')
export const createSavingsProfile = (body) => call('/api/savings/profiles', _json('POST', body))
export const deleteSavingsProfile = (id) => call(`/api/savings/profiles/${id}`, { method: 'DELETE' })
export const refitLearned  = (id)         => call(`/api/learned/${encodeURIComponent(id)}/refit`, { method: 'POST' })
// Past data from Home Assistant (core/history_import).
export const fetchHistoryImport  = (id) => call(`/api/history/import/${encodeURIComponent(id)}`)
export const runHistoryImport    = (id) => call(`/api/history/import/${encodeURIComponent(id)}`, { method: 'POST' })
export const removeHistoryImport = (id) => call(`/api/history/import/${encodeURIComponent(id)}`, { method: 'DELETE' })

const _json = (method, body) => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export const fetchEvPlan = (id) => call(`/api/vehicles/${encodeURIComponent(id)}/plan`)
export const saveEvWeeklyPlan = (id, weekly) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/plan`, _json('PUT', { weekly }))
export const setEvDayOverride = (id, date, override) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/plan/${date}`, _json('PUT', override))
export const clearEvDayOverride = (id, date) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/plan/${date}`, { method: 'DELETE' })
// What the user enters for a car's journey (core/journeys.JourneyEntry), by its departure date.
export const setEvJourney = (id, date, entry) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/journeys/${date}`, _json('PUT', entry))
export const clearEvJourney = (id, date) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/journeys/${date}`, { method: 'DELETE' })
export const saveEvDayTypeTargets = (id, targets) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/day_type_targets`, _json('PUT', { targets }))
// Day types (core/day_types): every person, the household and every car, by date.
export const fetchCalendar = (start, end) =>
  call(`/api/calendar?start=${start}&end=${end}`)
// Set a day type from start to end (both included); dayType null removes it.
export const setDayType = (owner, start, end, dayType) =>
  call('/api/calendar', _json('PUT', { owner, start, end, day_type: dayType }))
// Day types from Home Assistant calendars (server/calendars.py): setup help.
export const fetchCalendarSources = () => call('/api/calendar/sources')
// Public holidays by name (core/public_holidays): the countries and their
// regions, and the next holidays of a choice before it is saved.
export const fetchHolidayPlaces = (lang) => call(`/api/calendar/holiday-places?lang=${encodeURIComponent(lang)}`)
export const fetchHolidayPreview = (country, region, lang) =>
  call('/api/calendar/holiday-preview?' + new URLSearchParams(
    Object.entries({ country, region, lang }).filter(([, v]) => v)))
export const fetchCalendarSuggestions = (calendars, includeIgnored = false) =>
  call(`/api/calendar/suggestions?include_ignored=${includeIgnored}`
       + (calendars?.length ? `&calendars=${encodeURIComponent(calendars.join(','))}` : ''))
export const previewCalendarRule = (rule, calendars) =>
  call('/api/calendar/preview', _json('POST', { rule, calendars }))
export const readCalendars = (full = false) =>
  call(`/api/calendar/read?full=${full}`, { method: 'POST' })
// The car one person's or the household's day applies to (null: the calendar's).
export const setDayCar = (owner, date, car) =>
  call('/api/calendar/car', _json('PUT', { owner, date, car }))
export const startForceCharge = (id, socPct) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/force_charge?target_soc_pct=${socPct}`, { method: 'POST' })
export const stopForceCharge = (id) =>
  call(`/api/vehicles/${encodeURIComponent(id)}/force_charge`, { method: 'DELETE' })

export const disableChargepoint  = (id) => call(`/api/vehicles/${encodeURIComponent(id)}/disable`, { method: 'POST' })
export const enableChargepoint   = (id) => call(`/api/vehicles/${encodeURIComponent(id)}/disable`, { method: 'DELETE' })
export const setLedgerBasis      = (deviceId, basis) =>
  call(`/api/ledger/set_basis?device_id=${encodeURIComponent(deviceId)}&cost_basis_eur_per_kwh=${basis}`, { method: 'POST' })

export const triggerPlanRefresh  = () => call('/api/plan/refresh', { method: 'POST' })

export const fetchChargers = () => call('/api/chargers')
// Put a car (or "guest") on a charger; "none" drops its selection.
export const selectEvCharger = (vehicleId, chargerId) =>
  call(`/api/vehicles/${encodeURIComponent(vehicleId)}/charger?charger_id=${encodeURIComponent(chargerId)}`,
       { method: 'PUT' })
// How the guest car charges: "pv_only" or "instant".
export const setGuestMode = (mode) =>
  call(`/api/guest/mode?mode=${encodeURIComponent(mode)}`, { method: 'PUT' })

// ── Configuration editor (Devices tab) ──────────────────────────────────
// These calls report validation problems as a list, so they resolve to
// { ok, errors, ...body } instead of throwing on 4xx.
async function configCall(url, options) {
  let res
  try {
    res = await fetch(_apiBase + url, options)
  } catch (e) {
    return { ok: false, errors: [`Server not reachable: ${e.message}`] }
  }
  let body = null
  try { body = await res.json() } catch { /* empty or non-JSON body */ }
  if (res.ok) return { ok: true, errors: [], ...(body ?? {}) }
  const detail = body?.detail
  const errors = detail?.errors
    ?? (typeof detail === 'string' ? [detail] : [`${res.status} ${res.statusText}`])
  return { ok: false, status: res.status, errors }
}

export const fetchConfigSchema   = () => call('/api/config/schema')
export const fetchConfigFile     = () => call('/api/config/file')
export const fetchConfigEntities = () => call('/api/config/entities')
export const fetchNotifyTargets  = () => call('/api/config/notify_targets')
// kind: 'devices' | 'tariffs' | 'forecasts' | 'section'
export const validateConfigChange = (kind, id, value, create) =>
  configCall('/api/config/validate', _json('POST', { kind, id, value, create }))
export const saveConfigChange = (kind, id, value, revision, create) =>
  configCall(`/api/config/${kind === 'section' ? 'sections' : kind}/${encodeURIComponent(id)}`,
             _json('PUT', { value, revision, create }))
export const deleteConfigEntry = (kind, id, revision) =>
  configCall(`/api/config/${kind}/${encodeURIComponent(id)}?revision=${encodeURIComponent(revision)}`,
             { method: 'DELETE' })
export const setConfigSecret = (name, value) =>
  configCall(`/api/config/secrets/${encodeURIComponent(name)}`, _json('PUT', { value }))
export const deleteConfigSecret = (name) =>
  configCall(`/api/config/secrets/${encodeURIComponent(name)}`, { method: 'DELETE' })
export const reloadConfig = () => configCall('/api/config/reload', { method: 'POST' })
// Observe mode (#134): 'observe' | 'active', written to config.yaml and applied at once.
export const setDeviceControl = (id, control) =>
  configCall(`/api/config/devices/${encodeURIComponent(id)}/control`, _json('PUT', { control }))
// Device self-test (#218): the running test and the last results; start
// (switchOk: a switch / thermal load may be switched on and off) and stop.
export const fetchSelfTest = (id) => call(`/api/devices/${encodeURIComponent(id)}/self-test`)
export const startSelfTest = (id, switchOk = false) =>
  configCall(`/api/devices/${encodeURIComponent(id)}/self-test`, _json('POST', { switch_ok: switchOk }))
export const stopSelfTest = (id) =>
  configCall(`/api/devices/${encodeURIComponent(id)}/self-test`, { method: 'DELETE' })
// config.yaml as text (the editor of last resort, also when it is not valid YAML).
export const fetchConfigText = () => configCall('/api/config/text')
export const saveConfigText = (text, revision) =>
  configCall('/api/config/text', _json('PUT', { text, revision }))
// Small and cheap: whether config.yaml on disk differs from what is running.
export const fetchConfigState = () => call('/api/config/state')
// Savings slots since `start` (a Date), with their totals.
export const fetchSavingsSince = (start) =>
  call(`/api/savings/slots?start=${encodeURIComponent(start.toISOString())}${_profile()}`)

// Support page (server/support_api.py): sections, defaults and the issue form.
export const fetchSupport = () => call('/api/support')
/** The bundle's files as they would be shared (anonymised). */
export const previewSupportBundle = (body) => call('/api/support/preview', _json('POST', body))
/** The bundle file: `{ blob, disposition }`. */
export async function downloadSupportBundle(body) {
  const res = await fetch(_apiBase + '/api/support/bundle', _json('POST', body))
  if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`)
  return { blob: await res.blob(), disposition: res.headers.get('Content-Disposition') }
}

// Backup & move (server/backup_api.py): export the installation, import one.
export const fetchBackup = () => call('/api/backup')
/** The encrypted export: `{ blob, disposition }`. */
export async function downloadBackup(passphrase) {
  const res = await fetch(_apiBase + '/api/backup/export', _json('POST', { passphrase }))
  if (!res.ok) {
    let detail = null
    try { detail = (await res.json()).detail } catch { /* not JSON */ }
    throw new Error(typeof detail === 'string' ? detail : `${res.status} ${res.statusText}`)
  }
  return { blob: await res.blob(), disposition: res.headers.get('Content-Disposition') }
}
/**
 * Upload an export to be checked (XMLHttpRequest: fetch reports no upload
 * progress).  Resolves to `{ ok, status, report, errors }`; a refused import
 * (409) carries the report with its reasons.
 * @param {Blob} file @param {string} passphrase @param {(fraction: number) => void} [onProgress]
 */
/** What a refused upload (413) means, in words.  The answer's own text is a
 * proxy's, often HTML or empty, so it is not used. */
export const UPLOAD_TOO_LARGE =
  'The file is too large for something between the browser and Nornwatt, for example a proxy or '
  + "the add-on's connection through Home Assistant (413). Update the add-on to its latest version, "
  + 'or raise the upload limit of the proxy in front of Nornwatt.'

export function uploadBackup(file, passphrase, onProgress) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', _apiBase + '/api/backup/import')
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.setRequestHeader('X-Backup-Passphrase', encodeURIComponent(passphrase))
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total) }
    xhr.onerror = () => resolve({ ok: false, status: 0, report: null, errors: ['Server not reachable'] })
    xhr.onload = () => {
      let body = null
      try { body = JSON.parse(xhr.responseText) } catch { /* not JSON */ }
      if (xhr.status === 200) return resolve({ ok: true, status: 200, report: body, errors: [] })
      const detail = body?.detail
      const report = detail && typeof detail === 'object' && 'errors' in detail ? detail : null
      const errors = xhr.status === 413 ? [UPLOAD_TOO_LARGE]
        : report?.errors ?? [typeof detail === 'string' ? detail : `${xhr.status} ${xhr.statusText}`]
      resolve({ ok: false, status: xhr.status, report, errors })
    }
    xhr.send(file)
  })
}
export const discardBackupImport = () => configCall('/api/backup/import', { method: 'DELETE' })
export const applyBackupImport = (confirmedStopped) =>
  configCall('/api/backup/import/apply', _json('POST', { confirmed_stopped: confirmedStopped }))
