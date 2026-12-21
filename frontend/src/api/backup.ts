// Backup & move (server/backup_api.py): export the installation, import one.
import type { BackupReport } from '../lib/backup'
import { ApiError, apiBase, call, configCall, download, json } from './client'

export interface BackupInfo {
  version: string
  schema_version: number
  install_type: string
  min_passphrase: number
  extension: string
  pending: BackupReport | null
  last_import: (BackupReport & { applied_at?: string }) | null
  restart_requested: boolean
}

export const fetchBackup = () => call<BackupInfo>('/api/backup')
/** The encrypted export: `{ blob, disposition }`. */
export const downloadBackup = (passphrase: string) => download('/api/backup/export', json('POST', { passphrase }))

/** What a refused upload (413) means, in words.  The answer's own text is a
 *  proxy's, often HTML or empty, so it is not used. */
export const UPLOAD_TOO_LARGE
  = 'The file is too large for something between the browser and Nornwatt, for example a proxy or '
    + "the add-on's connection through Home Assistant (413). Update the add-on to its latest version, "
    + 'or raise the upload limit of the proxy in front of Nornwatt.'

export interface UploadResult { ok: boolean, status: number, report: BackupReport | null, errors: string[] }

/** Upload an export to be checked (XMLHttpRequest: fetch reports no upload
 *  progress).  A refused import (409) carries the report with its reasons. */
export function uploadBackup(file: Blob, passphrase: string, onProgress?: (fraction: number) => void): Promise<UploadResult> {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', apiBase + '/api/backup/import')
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.setRequestHeader('X-Backup-Passphrase', encodeURIComponent(passphrase))
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total) }
    xhr.onerror = () => resolve({ ok: false, status: 0, report: null, errors: ['Server not reachable'] })
    xhr.onload = () => {
      let body: unknown = null
      try { body = JSON.parse(xhr.responseText) } catch { /* not JSON */ }
      if (xhr.status === 200) return resolve({ ok: true, status: 200, report: body as BackupReport, errors: [] })
      const error = new ApiError(xhr.status, xhr.statusText, body)
      const detail = error.detail
      const report = detail && typeof detail === 'object' && 'errors' in detail ? detail as BackupReport : null
      resolve({ ok: false, status: xhr.status, report, errors: xhr.status === 413 ? [UPLOAD_TOO_LARGE] : error.errors })
    }
    xhr.send(file)
  })
}
export const discardBackupImport = () => configCall('/api/backup/import', { method: 'DELETE' })
export const applyBackupImport = (confirmedStopped: boolean) =>
  configCall<{ restart?: boolean, [key: string]: unknown }>('/api/backup/import/apply', json('POST', { confirmed_stopped: confirmedStopped }))
