// Backup & move (Settings): checks the form makes before it calls the API.

export interface BackupReport {
  ok: boolean
  errors: string[]
  notices: string[]
  source_version: string | null
  target_version: string
  source_schema: number | null
  target_schema: number
  created_at: string | null
  files: number
  size: number
}

/** Why the passphrase (typed twice) cannot be used yet, or null. */
export function passphraseProblem(passphrase: string, repeat: string, min: number): string | null {
  if (passphrase.length < min) return `At least ${min} characters.`
  if (passphrase !== repeat) return 'The two passphrases differ.'
  return null
}

/** Whether "Import and restart" may be pressed. */
export function canApply(report: BackupReport | null, confirmedStopped: boolean, busy: boolean): boolean {
  return !!report?.ok && confirmedStopped && !busy
}
