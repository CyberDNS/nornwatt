<script setup lang="ts">
// Support: turn a problem into a GitHub issue with an anonymised (and by
// default encrypted) support bundle.  Nothing leaves this page on its own: the
// user downloads the bundle and submits the pre-filled issue on GitHub.
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Download, ExternalLink, Eye, Lock, LockOpen } from '@lucide/vue'
import { downloadSupportBundle, fetchSupport, previewSupportBundle } from '../api.js'
import {
  CATEGORIES, type CategoryId, fileNameOf, formatSize, formatWindow, issueUrl,
} from '../lib/support'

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

const RANGES = [
  { hours: 1, label: '1 h' }, { hours: 6, label: '6 h' }, { hours: 24, label: '24 h' }, { hours: 72, label: '3 days' },
]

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

// <input type="datetime-local"> works in local time without a zone.
function toLocalInput(d: Date): string {
  const off = d.getTimezoneOffset() * 60_000
  return new Date(d.getTime() - off).toISOString().slice(0, 16)
}
// "Last N h": the window ends when the bundle is made, not when the button was pressed.
const endsNow = ref(true)
function setRange(hours: number) {
  endsNow.value = true
  const end = new Date()
  form.end = toLocalInput(end)
  form.start = toLocalInput(new Date(end.getTime() - hours * 3_600_000))
}

const start = computed(() => new Date(form.start))
const end = computed(() => new Date(form.end))
const windowProblem = computed(() => {
  if (!form.start || !form.end || isNaN(start.value.getTime()) || isNaN(end.value.getTime())) return 'Choose a start and an end.'
  if (end.value <= start.value) return 'The end must be after the start.'
  const max = info.value?.max_window_hours ?? 72
  if (end.value.getTime() - start.value.getTime() > max * 3_600_000) return `At most ${max / 24} days.`
  return null
})
const logsMissing = computed(() => {
  const since = info.value?.logs_since
  if (!form.sections.includes('logs') || windowProblem.value) return null
  if (!since) return 'Nornwatt has no log lines in memory yet.'
  return new Date(since) > start.value
    ? `Log lines are kept in memory since ${new Date(since).toLocaleString()} (the last restart): earlier ones are not in the bundle.`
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
    error.value = String((e as Error).message ?? e)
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
    error.value = String((e as Error).message ?? e)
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
  const id = file.startsWith('scenario/') ? 'scenario' : map[file]
  return info.value?.sections.find(s => s.id === id)?.title ?? 'Summary'
}

onMounted(async () => {
  setRange(6)
  try {
    info.value = await fetchSupport()
    form.sections = info.value!.sections.map(s => s.id)
  } catch (e) {
    loadError.value = String((e as Error).message ?? e)
  }
})
</script>

<template>
  <div class="cfg-ui">
    <div v-if="loadError" class="panel ev-error">Could not load the support page: {{ loadError }}</div>
    <div v-else-if="!info" class="text-muted-foreground py-4 text-sm">Loading…</div>

    <template v-else>
      <p class="panel-hint" style="margin:0 0 14px">
        Something doesn't work as expected? Describe it here, download a support bundle and open a problem report on
        GitHub with the bundle attached. The bundle holds what is needed to understand and replay the problem, with
        passwords, tokens, addresses and names removed. Nothing is sent from here: you see the bundle before you share it.
      </p>

      <!-- 1. The problem -->
      <section class="panel full cfg-form" data-testid="support-report">
        <h2>1 · What happened?</h2>
        <div class="cfg-grid">
          <label class="cfg-label cfg-wide">
            <span class="cfg-name">Short summary</span>
            <input v-model="form.title" type="text" placeholder="e.g. the battery charged from the grid at the evening peak" data-testid="support-title">
          </label>
          <label class="cfg-label">
            <span class="cfg-name">Which part?</span>
            <select v-model="form.category" data-testid="support-category">
              <option v-for="c in CATEGORIES" :key="c.id" :value="c.id">{{ c.label }}</option>
            </select>
          </label>
          <label class="cfg-label cfg-wide">
            <span class="cfg-name">What happened?</span>
            <textarea v-model="form.whatHappened" rows="4" data-testid="support-what" />
          </label>
          <label class="cfg-label cfg-wide">
            <span class="cfg-name">What did you expect?</span>
            <textarea v-model="form.expected" rows="3" data-testid="support-expected" />
          </label>
        </div>

        <h3>When?</h3>
        <div class="flex flex-wrap items-end gap-3">
          <label class="cfg-label">
            <span class="cfg-name">From</span>
            <input v-model="form.start" type="datetime-local" data-testid="support-start">
          </label>
          <label class="cfg-label">
            <span class="cfg-name">To</span>
            <input v-model="form.end" type="datetime-local" data-testid="support-end" @input="endsNow = false">
          </label>
          <div class="range-btns">
            <button v-for="r in RANGES" :key="r.hours" type="button" class="range-btn" @click="setRange(r.hours)">
              Last {{ r.label }}
            </button>
          </div>
        </div>
        <p v-if="windowProblem" class="text-destructive text-sm" role="alert">{{ windowProblem }}</p>
        <p v-else class="cfg-hint">{{ formatWindow(start, end) }}{{ endsNow ? ' and up to now' : '' }}</p>
      </section>

      <!-- 2. The bundle -->
      <section class="panel full cfg-form" data-testid="support-bundle">
        <h2>2 · Support bundle</h2>
        <p class="cfg-note">Choose what goes into the bundle. Everything is anonymised.</p>
        <div class="grid gap-2 sm:grid-cols-2">
          <label v-for="s in info.sections" :key="s.id" class="hover:bg-accent/40 flex gap-2.5 rounded-lg border p-2.5">
            <input v-model="form.sections" type="checkbox" :value="s.id" class="mt-0.5" :data-testid="'support-section-' + s.id">
            <span>
              <span class="block text-sm font-semibold">{{ s.title }}</span>
              <span class="text-muted-foreground block text-xs">{{ s.description }}</span>
            </span>
          </label>
        </div>
        <p v-if="logsMissing" class="cfg-hint">{{ logsMissing }}</p>

        <div class="cfg-grid">
          <label class="cfg-label">
            <span class="cfg-name">Log lines from level</span>
            <select v-model="form.logLevel" :disabled="!form.sections.includes('logs')">
              <option v-for="l in info.log_levels" :key="l" :value="l">{{ l.charAt(0) + l.slice(1).toLowerCase() }}</option>
            </select>
          </label>
        </div>
        <label class="flex items-start gap-2.5">
          <input v-model="form.placeholders" type="checkbox" class="mt-1" data-testid="support-placeholders">
          <span class="text-sm">
            <span class="font-semibold">Replace names</span> (recommended)
            <span class="text-muted-foreground block text-xs">
              Home Assistant entity ids, device labels and car names become <code>sensor.entity_1</code>, <code>Label 1</code>,
              <code>Vehicle 1</code>. Passwords, tokens, keys, IP addresses, host names, coordinates and serial numbers are
              always removed.
            </span>
          </span>
        </label>
        <label class="flex items-start gap-2.5">
          <input v-model="form.encrypt" type="checkbox" class="mt-1" data-testid="support-encrypt">
          <span class="text-sm">
            <span class="font-semibold">Encrypt for the Nornwatt maintainers</span> (recommended)
            <span class="text-muted-foreground block text-xs">
              GitHub issues are public. Encrypted, the bundle can be attached there and only the maintainers can open it.
              Without encryption anyone can read the (anonymised) bundle.
            </span>
          </span>
        </label>

        <div class="cfg-actions">
          <button type="button" class="btn btn-neutral" :disabled="!!busy || !!windowProblem || !form.sections.length"
                  data-testid="support-preview" @click="showPreview">
            <Eye class="size-4" /> {{ busy === 'preview' ? 'Collecting…' : 'Show what is shared' }}
          </button>
          <button type="button" class="btn btn-primary" :disabled="!!busy || !!windowProblem || !form.sections.length"
                  data-testid="support-download" @click="download">
            <Download class="size-4" />
            {{ busy === 'download' ? 'Making the bundle…' : 'Download bundle' }}
            <component :is="form.encrypt ? Lock : LockOpen" class="size-3.5 opacity-80" />
          </button>
          <span v-if="bundleName" class="cfg-hint" data-testid="support-downloaded">Downloaded {{ bundleName }}</span>
        </div>
        <p v-if="error" class="text-destructive text-sm" role="alert">{{ error }}</p>

        <div v-if="preview" class="flex flex-col gap-1.5" data-testid="support-preview-files">
          <p class="cfg-note">
            {{ previewCurrent ? 'The bundle holds these files' : 'Out of date: show it again to see the current choice' }}
            ({{ formatSize(preview.size) }} before compression{{ form.encrypt ? ', then encrypted' : '' }}):
          </p>
          <details v-for="f in preview.files" :key="f.name" class="rounded-lg border">
            <summary class="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm">
              <code class="font-semibold">{{ f.name }}</code>
              <span class="text-muted-foreground text-xs">{{ sectionTitle(f.name) }} · {{ formatSize(f.size) }}</span>
            </summary>
            <pre v-if="f.text != null" class="bg-muted max-h-96 overflow-auto border-t p-3 text-xs leading-relaxed">{{ f.text }}</pre>
            <p v-else class="text-muted-foreground border-t p-3 text-xs">
              Compressed numbers (power and state of charge per device every 5 minutes), no names.
            </p>
            <p v-if="f.truncated" class="text-muted-foreground border-t px-3 py-2 text-xs">Shown in part; the bundle holds all of it.</p>
          </details>
        </div>
      </section>

      <!-- 3. The issue -->
      <section class="panel full cfg-form" data-testid="support-issue">
        <h2>3 · Report it on GitHub</h2>
        <p class="cfg-note">
          Opens a new problem report with your description, the version ({{ info.version.version }}) and the time filled in.
          Sign in to GitHub, drag the downloaded bundle into the "Support bundle" field, check the text and submit.
        </p>
        <div class="cfg-actions">
          <a :href="issueHref ?? undefined" target="_blank" rel="noopener" class="btn btn-primary"
             :class="{ 'pointer-events-none opacity-50': !issueHref }" data-testid="support-open-issue">
            <ExternalLink class="size-4" /> Open problem report on GitHub
          </a>
          <span v-if="!bundleName" class="cfg-hint">Download the bundle first to attach it.</span>
        </div>
      </section>
    </template>
  </div>
</template>
