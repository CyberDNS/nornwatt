import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { i18n } from '@/i18n'
import BackupPanel from './BackupPanel.vue'

const pending = {
  ok: true, errors: [], notices: ['This export was made by a newer version (0.4.0-dev.1).'],
  source_version: '0.4.0-dev.1', target_version: '0.3.0', source_schema: 1, target_schema: 1,
  created_at: '2026-12-01T10:00:00+00:00', files: 5, size: 123_456,
}
let overrides: Record<string, unknown> = {}
const applyBackupImport = vi.fn(async () => ({ ok: true, errors: [] }))

vi.mock('../../api', () => ({
  fetchBackup: async () => ({
    version: '0.3.0', schema_version: 1, install_type: 'addon', min_passphrase: 8,
    extension: '.nwbackup', pending, last_import: null, restart_requested: false, ...overrides,
  }),
  applyBackupImport: (...args: unknown[]) => applyBackupImport(...(args as [])),
  discardBackupImport: vi.fn(async () => ({ ok: true, errors: [] })),
  downloadBackup: vi.fn(),
  uploadBackup: vi.fn(),
}))

async function mounted() {
  const el = document.createElement('div')
  document.body.appendChild(el)
  const app = createApp(BackupPanel)
  app.use(i18n)
  app.mount(el)
  for (let i = 0; i < 5; i++) await nextTick()
  await new Promise(r => setTimeout(r, 0))
  await nextTick()
  return { el, unmount: () => { app.unmount(); el.remove() } }
}
const q = (el: Element, id: string) => el.querySelector(`[data-testid="${id}"]`) as HTMLElement | null

afterEach(() => { applyBackupImport.mockClear(); overrides = {} })

describe('BackupPanel', () => {
  it('shows a checked import with its notice and keeps "Import" disabled until the box is ticked', async () => {
    const { el, unmount } = await mounted()
    expect(q(el, 'backup-import-report')?.textContent).toContain('0.4.0-dev.1')
    expect(q(el, 'backup-import-notice')?.textContent).toContain('newer version')
    const apply = q(el, 'backup-apply') as HTMLButtonElement
    expect(apply.disabled).toBe(true)
    apply.click()
    expect(applyBackupImport).not.toHaveBeenCalled()

    const box = q(el, 'backup-confirm-stopped') as HTMLInputElement
    box.checked = true
    box.dispatchEvent(new Event('change'))
    await nextTick()
    expect(apply.disabled).toBe(false)
    unmount()
  })

  it('says that the import was applied after the restart', async () => {
    overrides = {
      pending: null,
      last_import: { ...pending, applied_at: new Date().toISOString() },
    }
    const { el, unmount } = await mounted()
    const last = q(el, 'backup-last-import')
    expect(last?.textContent).toContain('Import applied')
    expect(last?.textContent).toContain('0.4.0-dev.1')
    expect(q(el, 'backup-import-report')).toBeNull()
    unmount()
  })
})
