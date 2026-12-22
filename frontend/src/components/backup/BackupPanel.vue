<script setup lang="ts">
// Backup & move: export this installation into one encrypted file, or import
// such a file (from another add-on channel or machine) and restart into it.
import { computed, onMounted, ref } from 'vue'
import { Download, Lock, RotateCcw, TriangleAlert, Upload, X } from '@lucide/vue'
import {
  applyBackupImport, discardBackupImport, downloadBackup, fetchBackup, readableError, uploadBackup,
} from '../../api'
import { type BackupReport, canApply, passphraseProblem } from '../../lib/backup'
import { fileNameOf, formatSize } from '../../lib/support'
import { fmt, fmtStamp } from '../../lib/format'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'

// Folder in the data folder that keeps the state before an import (a path, not text).
const PRE_IMPORT = 'pre-import'

interface BackupInfo {
  version: string
  schema_version: number
  install_type: string
  min_passphrase: number
  extension: string
  pending: BackupReport | null
  last_import: (BackupReport & { applied_at?: string }) | null
  restart_requested: boolean
}

const info = ref<BackupInfo | null>(null)
const loadError = ref<string | null>(null)

// ── export ──
const exportPass = ref('')
const exportRepeat = ref('')
const exporting = ref(false)
const exportError = ref<string | null>(null)
const exported = ref<string | null>(null)
const exportProblem = computed(() =>
  passphraseProblem(exportPass.value, exportRepeat.value, info.value?.min_passphrase ?? 8))

async function runExport() {
  if (exportProblem.value) return
  exporting.value = true
  exportError.value = null
  exported.value = null
  try {
    const { blob, disposition } = await downloadBackup(exportPass.value)
    const name = fileNameOf(disposition, 'nornwatt.nwbackup')
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = name
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
    exported.value = name
    exportPass.value = ''
    exportRepeat.value = ''
  } catch (e) {
    exportError.value = readableError(e)
  } finally {
    exporting.value = false
  }
}

// ── import ──
const file = ref<File | null>(null)
const importPass = ref('')
const uploading = ref(false)
const progress = ref(0)
const report = ref<BackupReport | null>(null)
const importErrors = ref<string[]>([])
const confirmedStopped = ref(false)
const applying = ref(false)
const restarting = ref(false)

function onFile(e: Event) {
  file.value = (e.target as HTMLInputElement).files?.[0] ?? null
  importErrors.value = []
}

async function runCheck() {
  if (!file.value || !importPass.value) return
  uploading.value = true
  progress.value = 0
  importErrors.value = []
  report.value = null
  confirmedStopped.value = false
  const result = await uploadBackup(file.value, importPass.value, (f: number) => { progress.value = f })
  uploading.value = false
  importPass.value = ''
  if (result.ok) report.value = result.report
  else importErrors.value = result.errors
}

async function discard() {
  await discardBackupImport()
  report.value = null
  confirmedStopped.value = false
}

const applyEnabled = computed(() => canApply(report.value, confirmedStopped.value, applying.value))

async function apply() {
  if (!applyEnabled.value) return
  applying.value = true
  importErrors.value = []
  const result = await applyBackupImport(true)
  applying.value = false
  if (!result.ok) {
    importErrors.value = result.errors
    return
  }
  restarting.value = true
  await waitForRestart()
}

// The old process answers for a moment longer: wait until a new one answers
// without a restart pending, then load the page again (everything changed).
async function waitForRestart() {
  const deadline = Date.now() + 10 * 60_000
  await new Promise(r => setTimeout(r, 2000))
  while (Date.now() < deadline) {
    try {
      const now = await fetchBackup()
      if (!now.restart_requested && !now.pending) {
        window.location.reload()
        return
      }
    } catch { /* restarting */ }
    await new Promise(r => setTimeout(r, 2000))
  }
  importErrors.value = [t('backup.import.noComeback')]
  restarting.value = false
}

const lastImport = computed(() => {
  const last = info.value?.last_import
  if (!last?.applied_at) return null
  return {
    from: last.source_version ?? t('backup.unknownVersion'),
    madeAt: last.created_at ? fmtStamp(last.created_at) : null,
    appliedAt: fmtStamp(last.applied_at),
    // Right after the restart: say that it worked.
    fresh: Date.now() - new Date(last.applied_at).getTime() < 15 * 60_000,
  }
})

const madeAt = computed(() =>
  report.value?.created_at ? fmtStamp(report.value.created_at) : null)

onMounted(async () => {
  try {
    info.value = await fetchBackup()
    report.value = info.value!.pending
  } catch (e) {
    loadError.value = readableError(e)
  }
})
</script>

<template>
  <div class="cfg-ui">
    <div v-if="loadError" class="panel ev-error">{{ $t('backup.loadError', { error: loadError }) }}</div>
    <div v-else-if="!info" class="text-muted-foreground py-4 text-sm">{{ $t('backup.loading') }}</div>

    <template v-else>
      <p class="panel-hint" style="margin:0 0 14px">
        <i18n-t keypath="backup.intro" scope="global">
          <template #version><strong>{{ info.version }}</strong></template>
        </i18n-t>
      </p>

      <!-- Export -->
      <section class="panel full cfg-form" data-testid="backup-export">
        <h2>{{ $t('backup.export.title') }}</h2>
        <p class="cfg-note">
          {{ $t('backup.export.note') }}
        </p>
        <div class="cfg-grid">
          <label class="cfg-label">
            <span class="cfg-name">{{ $t('backup.export.passphrase') }}</span>
            <input v-model="exportPass" type="password" autocomplete="new-password" data-testid="backup-export-pass">
          </label>
          <label class="cfg-label">
            <span class="cfg-name">{{ $t('backup.export.passphraseAgain') }}</span>
            <input v-model="exportRepeat" type="password" autocomplete="new-password" data-testid="backup-export-repeat">
          </label>
        </div>
        <p class="cfg-hint">
          {{ $t('backup.export.passphraseHint', { n: fmt(info.min_passphrase) }, info.min_passphrase) }}
        </p>
        <div class="cfg-actions">
          <button type="button" class="btn btn-primary" :disabled="exporting || !!exportProblem"
                  data-testid="backup-export-button" @click="runExport">
            <Download class="size-4" /> {{ exporting ? $t('backup.export.exporting') : $t('backup.export.button') }}
            <Lock class="size-3.5 opacity-80" />
          </button>
          <span v-if="exportPass && exportProblem" class="cfg-hint">{{ exportProblem }}</span>
        </div>
        <p v-if="exportError" class="text-destructive text-sm" role="alert">{{ exportError }}</p>
        <div v-if="exported" class="cfg-notice" role="status" data-testid="backup-exported">
          {{ $t('backup.export.downloaded', { name: exported }) }}
          <span class="block font-normal">
            {{ $t('backup.export.next') }}
          </span>
        </div>
      </section>

      <!-- Import -->
      <section class="panel full cfg-form" data-testid="backup-import">
        <h2>{{ $t('backup.import.title') }}</h2>
        <p class="cfg-note">
          <i18n-t keypath="backup.import.note" scope="global">
            <template #folder><code>{{ PRE_IMPORT }}</code></template>
          </i18n-t>
        </p>

        <div v-if="lastImport && !restarting && !report"
             :class="lastImport.fresh ? 'cfg-notice' : 'cfg-hint'" role="status" data-testid="backup-last-import">
          {{ lastImport.madeAt
            ? $t(lastImport.fresh ? 'backup.last.appliedMade' : 'backup.last.lastMade', { version: lastImport.from, made: lastImport.madeAt, applied: lastImport.appliedAt })
            : $t(lastImport.fresh ? 'backup.last.applied' : 'backup.last.last', { version: lastImport.from, applied: lastImport.appliedAt }) }}
          <span :class="lastImport.fresh ? 'block font-normal' : ''">
            <i18n-t keypath="backup.last.before" scope="global">
              <template #folder><code>{{ PRE_IMPORT }}</code></template>
            </i18n-t>
          </span>
        </div>

        <template v-if="restarting">
          <div class="cfg-pending" role="status" data-testid="backup-restarting">
            <RotateCcw class="size-4 animate-spin" /> {{ $t('backup.import.restarting') }}
          </div>
        </template>

        <template v-else-if="!report">
          <div class="cfg-grid">
            <label class="cfg-label">
              <span class="cfg-name">{{ $t('backup.import.file') }}</span>
              <input type="file" :accept="info.extension" data-testid="backup-import-file" @change="onFile">
            </label>
            <label class="cfg-label">
              <span class="cfg-name">{{ $t('backup.import.passphrase') }}</span>
              <input v-model="importPass" type="password" autocomplete="off" data-testid="backup-import-pass"
                     @keydown.enter="runCheck">
            </label>
          </div>
          <div class="cfg-actions">
            <button type="button" class="btn btn-neutral" :disabled="uploading || !file || !importPass"
                    data-testid="backup-import-check" @click="runCheck">
              <Upload class="size-4" />
              {{ uploading ? $t('backup.import.uploading', { percent: fmt(progress * 100) }) : $t('backup.import.check') }}
            </button>
            <span class="cfg-hint">{{ $t('backup.import.nothingChanges') }}</span>
          </div>
        </template>

        <div v-if="importErrors.length" class="flex flex-col gap-1 rounded-lg border border-destructive/40 p-3"
             role="alert" data-testid="backup-import-errors">
          <p class="text-destructive text-sm font-semibold">{{ $t('backup.import.cannot') }}</p>
          <p v-for="(e, i) in importErrors" :key="i" class="text-destructive text-sm">{{ backendText(e) }}</p>
        </div>

        <template v-if="report?.ok && !restarting">
          <div class="cfg-notice" role="status" data-testid="backup-import-report">
            {{ $t('backup.report.ok') }}
            <span class="block font-normal">
              {{ madeAt
                ? $t('backup.report.madeOn', { version: report.source_version ?? $t('backup.unknownVersion'), made: madeAt, n: fmt(report.files), size: formatSize(report.size) }, report.files)
                : $t('backup.report.made', { version: report.source_version ?? $t('backup.unknownVersion'), n: fmt(report.files), size: formatSize(report.size) }, report.files) }}
            </span>
          </div>
          <p v-for="(n, i) in report.notices" :key="i" class="cfg-pending" data-testid="backup-import-notice">
            {{ backendText(n) }}
          </p>
          <div class="flex gap-2.5 rounded-lg border border-[var(--warning)] bg-[var(--warning-soft)] p-3"
               data-testid="backup-two-instances">
            <TriangleAlert class="mt-0.5 size-5 shrink-0 text-[var(--warning)]" />
            <div class="text-sm">
              <p class="font-semibold">{{ $t('backup.report.stopFirst') }}</p>
              <p>
                {{ $t('backup.report.stopWhy') }}
              </p>
            </div>
          </div>
          <label class="flex items-start gap-2.5">
            <input v-model="confirmedStopped" type="checkbox" class="mt-1" data-testid="backup-confirm-stopped">
            <span class="text-sm">{{ $t('backup.report.confirmStopped') }}</span>
          </label>
          <div class="cfg-actions">
            <button type="button" class="btn btn-danger" :disabled="!applyEnabled"
                    data-testid="backup-apply" @click="apply">
              <RotateCcw class="size-4" /> {{ applying ? $t('backup.report.restarting') : $t('backup.report.apply') }}
            </button>
            <button type="button" class="btn btn-neutral" data-testid="backup-discard" @click="discard">
              <X class="size-4" /> {{ $t('backup.actions.cancel') }}
            </button>
          </div>
        </template>
      </section>
    </template>
  </div>
</template>
