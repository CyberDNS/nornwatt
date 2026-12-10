<script setup lang="ts">
// Backup & move: export this installation into one encrypted file, or import
// such a file (from another add-on channel or machine) and restart into it.
import { computed, onMounted, ref } from 'vue'
import { Download, Lock, RotateCcw, TriangleAlert, Upload, X } from '@lucide/vue'
import {
  applyBackupImport, discardBackupImport, downloadBackup, fetchBackup, uploadBackup,
} from '../../api.js'
import { type BackupReport, canApply, passphraseProblem } from '../../lib/backup'
import { fileNameOf, formatSize } from '../../lib/support'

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
    exportError.value = String((e as Error).message ?? e)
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
  importErrors.value = ['Nornwatt did not come back within 10 minutes. Look at the add-on log.']
  restarting.value = false
}

const lastImport = computed(() => {
  const last = info.value?.last_import
  if (!last?.applied_at) return null
  return {
    from: last.source_version ?? '(unknown version)',
    madeAt: last.created_at ? new Date(last.created_at).toLocaleString() : null,
    appliedAt: new Date(last.applied_at).toLocaleString(),
    // Right after the restart: say that it worked.
    fresh: Date.now() - new Date(last.applied_at).getTime() < 15 * 60_000,
  }
})

const madeAt = computed(() =>
  report.value?.created_at ? new Date(report.value.created_at).toLocaleString() : null)

onMounted(async () => {
  try {
    info.value = await fetchBackup()
    report.value = info.value!.pending
  } catch (e) {
    loadError.value = String((e as Error).message ?? e)
  }
})
</script>

<template>
  <div class="cfg-ui">
    <div v-if="loadError" class="panel ev-error">Could not load: {{ loadError }}</div>
    <div v-else-if="!info" class="text-muted-foreground py-4 text-sm">Loading…</div>

    <template v-else>
      <p class="panel-hint" style="margin:0 0 14px">
        Move Nornwatt to another add-on channel (dev, edge, stable) or another machine without starting over:
        export here, import in the other installation. Its plan, savings, history and learned forecasts carry on.
        This installation runs Nornwatt <strong>{{ info.version }}</strong>.
      </p>

      <!-- Export -->
      <section class="panel full cfg-form" data-testid="backup-export">
        <h2>Export this installation</h2>
        <p class="cfg-note">
          One file with the configuration, the secrets and all stored data: history, plans, savings, ledger and
          learned models. It is always encrypted with a passphrase you choose.
        </p>
        <div class="cfg-grid">
          <label class="cfg-label">
            <span class="cfg-name">Passphrase</span>
            <input v-model="exportPass" type="password" autocomplete="new-password" data-testid="backup-export-pass">
          </label>
          <label class="cfg-label">
            <span class="cfg-name">Passphrase again</span>
            <input v-model="exportRepeat" type="password" autocomplete="new-password" data-testid="backup-export-repeat">
          </label>
        </div>
        <p class="cfg-hint">
          At least {{ info.min_passphrase }} characters. Nobody can open the file without it, not even the Nornwatt
          maintainers. Keep the file safe: it holds your passwords and tokens.
        </p>
        <div class="cfg-actions">
          <button type="button" class="btn btn-primary" :disabled="exporting || !!exportProblem"
                  data-testid="backup-export-button" @click="runExport">
            <Download class="size-4" /> {{ exporting ? 'Exporting…' : 'Export' }}
            <Lock class="size-3.5 opacity-80" />
          </button>
          <span v-if="exportPass && exportProblem" class="cfg-hint">{{ exportProblem }}</span>
        </div>
        <p v-if="exportError" class="text-destructive text-sm" role="alert">{{ exportError }}</p>
        <div v-if="exported" class="cfg-notice" role="status" data-testid="backup-exported">
          ✓ Downloaded {{ exported }}.
          <span class="block font-normal">
            Next: install the other Nornwatt, import this file there, and stop this add-on once the import is done.
            Two running Nornwatts fight over the same devices.
          </span>
        </div>
      </section>

      <!-- Import -->
      <section class="panel full cfg-form" data-testid="backup-import">
        <h2>Import an export</h2>
        <p class="cfg-note">
          Replaces the configuration, the secrets and all data of this installation with those of the export, then
          restarts Nornwatt. The current state is kept in the folder <code>pre-import</code> of the data folder.
        </p>

        <div v-if="lastImport && !restarting && !report"
             :class="lastImport.fresh ? 'cfg-notice' : 'cfg-hint'" role="status" data-testid="backup-last-import">
          <template v-if="lastImport.fresh">✓ Import applied: </template>
          <template v-else>Last import: </template>
          the export of Nornwatt {{ lastImport.from }}<template v-if="lastImport.madeAt"> made on
            {{ lastImport.madeAt }}</template>, applied on {{ lastImport.appliedAt }}.
          <span :class="lastImport.fresh ? 'block font-normal' : ''">
            The state before it is in <code>pre-import</code>. Stop the installation it came from if it still runs.
          </span>
        </div>

        <template v-if="restarting">
          <div class="cfg-pending" role="status" data-testid="backup-restarting">
            <RotateCcw class="size-4 animate-spin" /> Nornwatt is restarting with the imported data…
          </div>
        </template>

        <template v-else-if="!report">
          <div class="cfg-grid">
            <label class="cfg-label">
              <span class="cfg-name">Export file</span>
              <input type="file" :accept="info.extension" data-testid="backup-import-file" @change="onFile">
            </label>
            <label class="cfg-label">
              <span class="cfg-name">Its passphrase</span>
              <input v-model="importPass" type="password" autocomplete="off" data-testid="backup-import-pass"
                     @keydown.enter="runCheck">
            </label>
          </div>
          <div class="cfg-actions">
            <button type="button" class="btn btn-neutral" :disabled="uploading || !file || !importPass"
                    data-testid="backup-import-check" @click="runCheck">
              <Upload class="size-4" />
              {{ uploading ? `Uploading and checking… ${Math.round(progress * 100)} %` : 'Check the file' }}
            </button>
            <span class="cfg-hint">Nothing changes until you confirm.</span>
          </div>
        </template>

        <div v-if="importErrors.length" class="flex flex-col gap-1 rounded-lg border border-destructive/40 p-3"
             role="alert" data-testid="backup-import-errors">
          <p class="text-destructive text-sm font-semibold">This export cannot be imported. Nothing was changed.</p>
          <p v-for="(e, i) in importErrors" :key="i" class="text-destructive text-sm">{{ e }}</p>
        </div>

        <template v-if="report?.ok && !restarting">
          <div class="cfg-notice" role="status" data-testid="backup-import-report">
            ✓ The export can be imported.
            <span class="block font-normal">
              Made by Nornwatt {{ report.source_version ?? '(unknown version)' }}<template v-if="madeAt">
                on {{ madeAt }}</template>: {{ report.files }} files, {{ formatSize(report.size) }}.
            </span>
          </div>
          <p v-for="(n, i) in report.notices" :key="i" class="cfg-pending" data-testid="backup-import-notice">
            {{ n }}
          </p>
          <div class="flex gap-2.5 rounded-lg border border-[var(--warning)] bg-[var(--warning-soft)] p-3"
               data-testid="backup-two-instances">
            <TriangleAlert class="mt-0.5 size-5 shrink-0 text-[var(--warning)]" />
            <div class="text-sm">
              <p class="font-semibold">Stop the installation this export comes from first.</p>
              <p>
                Two running Nornwatts fight over the same devices and Home Assistant entities: setpoints flip
                back and forth. Stop the old add-on in Home Assistant before you import.
              </p>
            </div>
          </div>
          <label class="flex items-start gap-2.5">
            <input v-model="confirmedStopped" type="checkbox" class="mt-1" data-testid="backup-confirm-stopped">
            <span class="text-sm">I have stopped the installation this export comes from.</span>
          </label>
          <div class="cfg-actions">
            <button type="button" class="btn btn-danger" :disabled="!applyEnabled"
                    data-testid="backup-apply" @click="apply">
              <RotateCcw class="size-4" /> {{ applying ? 'Restarting…' : 'Import and restart' }}
            </button>
            <button type="button" class="btn btn-neutral" data-testid="backup-discard" @click="discard">
              <X class="size-4" /> Cancel
            </button>
          </div>
        </template>
      </section>
    </template>
  </div>
</template>
