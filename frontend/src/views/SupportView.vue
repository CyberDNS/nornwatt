<script setup lang="ts">
// Support: turn a problem into a GitHub issue with an anonymised (and by
// default encrypted) support bundle.  Nothing leaves this page on its own: the
// user downloads the bundle and submits the pre-filled issue on GitHub.
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Download, ExternalLink, Eye, Lock, LockOpen } from '@lucide/vue'
import { downloadSupportBundle, fetchSupport, previewSupportBundle, readableError } from '../api'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import {
  CATEGORIES, type CategoryId, categoryLabel, fileNameOf, formatSize, formatWindow, issueUrl,
} from '../lib/support'
import { fmt, fmtStamp, fromWallInput, toWallInput } from '../lib/format'

// What an entity id becomes in the bundle (an entity id, not text).
const ENTITY_PLACEHOLDER = 'sensor.entity_1'

interface Section { id: string, title: string, description: string }
interface SupportInfo {
  sections: Section[]
  max_window_hours: number
  log_levels: string[]
  logs_since: string | null
  recipient: string
  version: { version: string }
  install_type: string
  issue_url: string
  issue_template: string
}
interface PreviewFile { name: string, size: number, text: string | null, truncated: boolean }

const RANGES = [1, 6, 24, 72]
/** "Last 6 h", "Last 3 days". */
const rangeLabel = (hours: number) => (hours % 24 || hours < 48
  ? t('support.window.lastHours', { n: fmt(hours) })
  : t('support.window.lastDays', { n: fmt(hours / 24) }, hours / 24))
// How the log levels of the server read.
const LOG_LEVELS: Record<string, () => string> = {
  DEBUG: () => t('support.logLevel.debug'),
  INFO: () => t('support.logLevel.info'),
  WARNING: () => t('support.logLevel.warning'),
  ERROR: () => t('support.logLevel.error'),
}
const logLevelLabel = (l: string) => LOG_LEVELS[l]?.() ?? l

const info = ref<SupportInfo | null>(null)
const loadError = ref<string | null>(null)

const form = reactive({
  title: '',
  category: 'plan' as CategoryId,
  whatHappened: '',
  expected: '',
  start: '',
  end: '',
  sections: [] as string[],
  logLevel: 'INFO',
  placeholders: true,
  encrypt: true,
})

const preview = ref<{ files: PreviewFile[], size: number } | null>(null)
const previewFor = ref('')
const busy = ref<'preview' | 'download' | null>(null)
const error = ref<string | null>(null)
const bundleName = ref<string | null>(null)

// <input type="datetime-local"> works in wall-clock time without a zone:
// the installation's.
const toLocalInput = toWallInput
// "Last N h": the window ends when the bundle is made, not when the button was pressed.
const endsNow = ref(true)
function setRange(hours: number) {
  endsNow.value = true
  const end = new Date()
  form.end = toLocalInput(end)
  form.start = toLocalInput(new Date(end.getTime() - hours * 3_600_000))
}

const start = computed(() => fromWallInput(form.start))
const end = computed(() => fromWallInput(form.end))
const windowProblem = computed(() => {
  if (!form.start || !form.end || isNaN(start.value.getTime()) || isNaN(end.value.getTime())) return t('support.window.choose')
  if (end.value <= start.value) return t('support.window.endAfterStart')
  const max = info.value?.max_window_hours ?? 72
  if (end.value.getTime() - start.value.getTime() > max * 3_600_000) return t('support.window.atMostDays', { n: fmt(max / 24, Number.isInteger(max / 24) ? 0 : 1) }, max / 24)
  return null
})
const logsMissing = computed(() => {
  const since = info.value?.logs_since
  if (!form.sections.includes('logs') || windowProblem.value) return null
  if (!since) return t('support.logs.none')
  return new Date(since) > start.value
    ? t('support.logs.since', { when: fmtStamp(since) })
    : null
})

function body() {
  const now = new Date()
  return {
    start: start.value.toISOString(),
    end: (endsNow.value && now > end.value ? now : end.value).toISOString(),
    sections: form.sections,
    log_level: form.logLevel,
    placeholders: form.placeholders,
    encrypt: form.encrypt,
    category: form.category,
    what_happened: form.whatHappened,
    expected: form.expected,
  }
}
// What the preview was made for, to know when it is out of date.
const bodyKey = computed(() => JSON.stringify({ ...form, encrypt: undefined }))
const previewCurrent = computed(() => preview.value != null && previewFor.value === bodyKey.value)
watch(bodyKey, () => { bundleName.value = null })

async function showPreview() {
  if (windowProblem.value) return
  busy.value = 'preview'
  error.value = null
  try {
    const key = bodyKey.value
    preview.value = await previewSupportBundle(body())
    previewFor.value = key
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = null
  }
}

async function download() {
  if (windowProblem.value) return
  busy.value = 'download'
  error.value = null
  try {
    const { blob, disposition } = await downloadSupportBundle(body())
    const name = fileNameOf(disposition, 'nornwatt-support.zip')
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = name
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 60_000)
    bundleName.value = name
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = null
  }
}

const issueHref = computed(() => {
  if (!info.value || windowProblem.value) return null
  return issueUrl(
    { title: form.title, category: form.category, whatHappened: form.whatHappened,
      expected: form.expected, start: start.value, end: end.value },
    { issueUrl: info.value.issue_url, template: info.value.issue_template,
      version: info.value.version.version, installType: info.value.install_type,
      bundleName: bundleName.value, encrypted: form.encrypt },
  )
})

const sectionTitle = (file: string) => {
  const map: Record<string, string> = {
    'system.json': 'system', 'devices.json': 'devices', 'config.yaml': 'config', 'status.json': 'status',
    'plan_inputs.json': 'status', 'plans.json': 'plans', 'execution.json': 'execution',
    'savings.json': 'savings', 'log.txt': 'logs',
  }
  const id = file.startsWith('scenario/') ? 'scenario' : file.startsWith('plan_inputs/') ? 'plans' : map[file]
  return info.value?.sections.find(s => s.id === id)?.title ?? t('support.preview.summary')
}

onMounted(async () => {
  setRange(6)
  try {
    info.value = await fetchSupport()
    form.sections = info.value!.sections.map(s => s.id)
  } catch (e) {
    loadError.value = readableError(e)
  }
})
</script>

<template>
  <div class="cfg-ui">
    <div v-if="loadError" class="panel ev-error">{{ $t('support.loadError', { error: loadError }) }}</div>
    <div v-else-if="!info" class="text-muted-foreground py-4 text-sm">{{ $t('support.loading') }}</div>

    <template v-else>
      <p class="panel-hint" style="margin:0 0 14px">
        {{ $t('support.intro') }}
      </p>

      <!-- 1. The problem -->
      <section class="panel full cfg-form" data-testid="support-report">
        <h2>{{ $t('support.report.title') }}</h2>
        <div class="cfg-grid">
          <label class="cfg-label cfg-wide">
            <span class="cfg-name">{{ $t('support.report.summary') }}</span>
            <input v-model="form.title" type="text" :placeholder="$t('support.report.summaryPlaceholder')" data-testid="support-title">
          </label>
          <label class="cfg-label">
            <span class="cfg-name">{{ $t('support.report.category') }}</span>
            <select v-model="form.category" data-testid="support-category">
              <option v-for="c in CATEGORIES" :key="c.id" :value="c.id">{{ categoryLabel(c.id) }}</option>
            </select>
          </label>
          <label class="cfg-label cfg-wide">
            <span class="cfg-name">{{ $t('support.report.whatHappened') }}</span>
            <textarea v-model="form.whatHappened" rows="4" data-testid="support-what" />
          </label>
          <label class="cfg-label cfg-wide">
            <span class="cfg-name">{{ $t('support.report.expected') }}</span>
            <textarea v-model="form.expected" rows="3" data-testid="support-expected" />
          </label>
        </div>

        <h3>{{ $t('support.window.title') }}</h3>
        <div class="flex flex-wrap items-end gap-3">
          <label class="cfg-label">
            <span class="cfg-name">{{ $t('support.window.from') }}</span>
            <input v-model="form.start" type="datetime-local" data-testid="support-start">
          </label>
          <label class="cfg-label">
            <span class="cfg-name">{{ $t('support.window.to') }}</span>
            <input v-model="form.end" type="datetime-local" data-testid="support-end" @input="endsNow = false">
          </label>
          <div class="range-btns">
            <button v-for="h in RANGES" :key="h" type="button" class="range-btn" @click="setRange(h)">
              {{ rangeLabel(h) }}
            </button>
          </div>
        </div>
        <p v-if="windowProblem" class="text-destructive text-sm" role="alert">{{ windowProblem }}</p>
        <p v-else class="cfg-hint">{{ endsNow ? $t('support.window.upToNow', { window: formatWindow(start, end) }) : formatWindow(start, end) }}</p>
      </section>

      <!-- 2. The bundle -->
      <section class="panel full cfg-form" data-testid="support-bundle">
        <h2>{{ $t('support.bundle.title') }}</h2>
        <p class="cfg-note">{{ $t('support.bundle.choose') }}</p>
        <div class="grid gap-2 sm:grid-cols-2">
          <label v-for="s in info.sections" :key="s.id" class="hover:bg-accent/40 flex gap-2.5 rounded-lg border p-2.5">
            <input v-model="form.sections" type="checkbox" :value="s.id" class="mt-0.5" :data-testid="'support-section-' + s.id">
            <span>
              <span class="block text-sm font-semibold">{{ backendText(s.title) }}</span>
              <span class="text-muted-foreground block text-xs">{{ backendText(s.description) }}</span>
            </span>
          </label>
        </div>
        <p v-if="logsMissing" class="cfg-hint">{{ logsMissing }}</p>

        <div class="cfg-grid">
          <label class="cfg-label">
            <span class="cfg-name">{{ $t('support.bundle.logLevel') }}</span>
            <select v-model="form.logLevel" :disabled="!form.sections.includes('logs')">
              <option v-for="l in info.log_levels" :key="l" :value="l">{{ logLevelLabel(l) }}</option>
            </select>
          </label>
        </div>
        <label class="flex items-start gap-2.5">
          <input v-model="form.placeholders" type="checkbox" class="mt-1" data-testid="support-placeholders">
          <span class="text-sm">
            <i18n-t keypath="support.bundle.placeholders" scope="global">
              <template #name><span class="font-semibold">{{ $t('support.bundle.placeholdersName') }}</span></template>
            </i18n-t>
            <span class="text-muted-foreground block text-xs">
              <i18n-t keypath="support.bundle.placeholdersHint" scope="global">
                <template #entity><code>{{ ENTITY_PLACEHOLDER }}</code></template>
                <template #label><code>{{ $t('support.bundle.placeholderLabel') }}</code></template>
                <template #vehicle><code>{{ $t('support.bundle.placeholderVehicle') }}</code></template>
              </i18n-t>
            </span>
          </span>
        </label>
        <label class="flex items-start gap-2.5">
          <input v-model="form.encrypt" type="checkbox" class="mt-1" data-testid="support-encrypt">
          <span class="text-sm">
            <i18n-t keypath="support.bundle.encrypt" scope="global">
              <template #name><span class="font-semibold">{{ $t('support.bundle.encryptName') }}</span></template>
            </i18n-t>
            <span class="text-muted-foreground block text-xs">
              {{ $t('support.bundle.encryptHint') }}
            </span>
          </span>
        </label>

        <div class="cfg-actions">
          <button type="button" class="btn btn-neutral" :disabled="!!busy || !!windowProblem || !form.sections.length"
                  data-testid="support-preview" @click="showPreview">
            <Eye class="size-4" /> {{ busy === 'preview' ? $t('support.bundle.collecting') : $t('support.bundle.preview') }}
          </button>
          <button type="button" class="btn btn-primary" :disabled="!!busy || !!windowProblem || !form.sections.length"
                  data-testid="support-download" @click="download">
            <Download class="size-4" />
            {{ busy === 'download' ? $t('support.bundle.making') : $t('support.bundle.download') }}
            <component :is="form.encrypt ? Lock : LockOpen" class="size-3.5 opacity-80" />
          </button>
          <span v-if="bundleName" class="cfg-hint" data-testid="support-downloaded">{{ $t('support.bundle.downloaded', { name: bundleName }) }}</span>
        </div>
        <p v-if="error" class="text-destructive text-sm" role="alert">{{ error }}</p>

        <div v-if="preview" class="flex flex-col gap-1.5" data-testid="support-preview-files">
          <p class="cfg-note">
            {{ $t(previewCurrent
              ? (form.encrypt ? 'support.preview.filesEncrypted' : 'support.preview.files')
              : (form.encrypt ? 'support.preview.outOfDateEncrypted' : 'support.preview.outOfDate'), { size: formatSize(preview.size) }) }}
          </p>
          <details v-for="f in preview.files" :key="f.name" class="rounded-lg border">
            <summary class="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm">
              <code class="font-semibold">{{ f.name }}</code>
              <span class="text-muted-foreground text-xs">{{ sectionTitle(f.name) }} · {{ formatSize(f.size) }}</span>
            </summary>
            <pre v-if="f.text != null" class="bg-muted max-h-96 overflow-auto border-t p-3 text-xs leading-relaxed">{{ f.text }}</pre>
            <p v-else class="text-muted-foreground border-t p-3 text-xs">{{ $t('support.preview.notText') }}</p>
            <p v-if="f.truncated" class="text-muted-foreground border-t px-3 py-2 text-xs">{{ $t('support.preview.truncated') }}</p>
          </details>
        </div>
      </section>

      <!-- 3. The issue -->
      <section class="panel full cfg-form" data-testid="support-issue">
        <h2>{{ $t('support.issue.title') }}</h2>
        <p class="cfg-note">
          {{ $t('support.issue.hint', { version: info.version.version }) }}
        </p>
        <div class="cfg-actions">
          <a :href="issueHref ?? undefined" target="_blank" rel="noopener" class="btn btn-primary"
             :class="{ 'pointer-events-none opacity-50': !issueHref }" data-testid="support-open-issue">
            <ExternalLink class="size-4" /> {{ $t('support.issue.open') }}
          </a>
          <span v-if="!bundleName" class="cfg-hint">{{ $t('support.issue.downloadFirst') }}</span>
        </div>
      </section>
    </template>
  </div>
</template>
