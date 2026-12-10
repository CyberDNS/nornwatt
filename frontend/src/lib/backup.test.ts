import { describe, expect, it } from 'vitest'
import { type BackupReport, canApply, passphraseProblem } from './backup'

const ok: BackupReport = {
  ok: true, errors: [], notices: [], source_version: '0.3.0', target_version: '0.3.0',
  source_schema: 1, target_schema: 1, created_at: null, files: 4, size: 1000,
}

describe('passphraseProblem', () => {
  it('needs the minimum length and the same text twice', () => {
    expect(passphraseProblem('short', 'short', 8)).toMatch(/8 characters/)
    expect(passphraseProblem('long enough', 'long enougH', 8)).toMatch(/differ/)
    expect(passphraseProblem('long enough', 'long enough', 8)).toBeNull()
  })
})

describe('canApply', () => {
  it('needs a checked import and the confirmation that the old one is stopped', () => {
    expect(canApply(ok, false, false)).toBe(false)
    expect(canApply(ok, true, false)).toBe(true)
    expect(canApply(ok, true, true)).toBe(false)
    expect(canApply({ ...ok, ok: false, errors: ['too new'] }, true, false)).toBe(false)
    expect(canApply(null, true, false)).toBe(false)
  })
})
