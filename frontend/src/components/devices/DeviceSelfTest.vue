<script setup lang="ts">
import InfoHint from '../InfoHint.vue'
import type { SelfTestInfo, SelfTestRun } from '../../lib/selfTest'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchSelfTest, startSelfTest, stopSelfTest } from '../../api'
import { fmtDateTime, fmtPower } from '../../lib/format'
import { KIND_TEXT, RESULT_PILLS, RESULT_TITLES, STEP_CLASSES, STEP_TITLES } from '../../lib/selfTest'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'

// Device self-test (#218): Nornwatt sends each command the device supports,
// watches whether the measured power follows, and releases the device
// afterwards.  Start / stop, the step table of the running or last test.
const props = defineProps<{ deviceId: string }>()
const emit = defineEmits<{ changed: [] }>()

const info = ref<SelfTestInfo | null>(null)
const busy = ref(false)
const errors = ref<string[]>([])
const switchOk = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined

const run = computed<SelfTestRun | null>(() => info.value?.running ?? info.value?.last ?? null)
const running = computed(() => info.value?.running != null)
const kind = computed(() => info.value?.kind ?? null)

async function load() {
  clearTimeout(timer)
  try {
    info.value = await fetchSelfTest(props.deviceId)
  } catch { /* keep what is shown */ }
  // While a test runs, follow it closely.
  if (info.value?.running) timer = setTimeout(load, 3000)
}
onMounted(load)
onUnmounted(() => clearTimeout(timer))
watch(() => props.deviceId, load)

async function start() {
  errors.value = []
  busy.value = true
  const res = await startSelfTest(props.deviceId, switchOk.value)
  busy.value = false
  if (!res.ok) { errors.value = res.errors; return }
  info.value = res as unknown as SelfTestInfo
  switchOk.value = false
  emit('changed')
  load()
}
async function stop() {
  busy.value = true
  const res = await stopSelfTest(props.deviceId)
  busy.value = false
  if (!res.ok) errors.value = res.errors
  else info.value = res as unknown as SelfTestInfo
  emit('changed')
}

const signed = (w: number | null | undefined) => (w == null ? '—' : `${w > 0.5 ? '+' : ''}${fmtPower(w)}`)
const reaction = (s: number | null) => (s == null ? '—' : t('common.duration.seconds', { n: Math.round(s) }))
</script>

<template>
  <div v-if="info?.available" class="full panel" data-testid="self-test">
    <div class="panel-head">
      <h2>{{ $t('devices.selfTest.title') }} <InfoHint>
        {{ $t('devices.selfTest.about') }}
        <template v-if="kind">{{ KIND_TEXT[kind] }}</template>
        {{ $t('devices.selfTest.duration') }}
      </InfoHint></h2>
      <span v-if="running" class="pill pill-warn" data-testid="self-test-result">{{ $t('devices.badge.running') }}</span>
      <span v-else-if="run?.result" class="pill" :class="RESULT_PILLS[run.result]" data-testid="self-test-result">
        {{ RESULT_TITLES[run.result] ?? run.result }}
      </span>
      <span v-else class="pill pill-off" data-testid="self-test-result">{{ $t('devices.selfTest.notTestedYet') }}</span>
      <span class="ev-actions-spacer" />
      <button
        v-if="running" type="button" class="btn btn-neutral" :disabled="busy"
        data-testid="self-test-stop" @click="stop"
      >
        {{ $t('devices.selfTest.stop') }}
      </button>
      <button
        v-else type="button" class="btn btn-primary" :disabled="busy || (kind === 'thermal_load' && !switchOk)"
        data-testid="self-test-start" @click="start"
      >
        {{ busy ? $t('devices.selfTest.starting') : run ? $t('devices.selfTest.again') : $t('devices.selfTest.start') }}
      </button>
    </div>

    <label v-if="kind === 'thermal_load' && !running" class="flex items-center gap-2 text-sm switch-ok">
      <input v-model="switchOk" type="checkbox" data-testid="self-test-switch-ok">
      {{ $t('devices.selfTest.switchOk') }}
    </label>

    <ul v-if="errors.length" class="ev-error">
      <li v-for="e in errors" :key="e">{{ backendText(e) }}</li>
    </ul>

    <template v-if="run">
      <p class="self-test-when" data-testid="self-test-summary">
        <template v-if="running">{{ $t('devices.selfTest.started', { at: fmtDateTime(run.started_at) }) }}</template>
        <template v-else>
          {{ fmtDateTime(run.finished_at ?? run.started_at) }}: {{ backendText(run.message) }}
        </template>
      </p>
      <div class="table-scroll">
        <table data-testid="self-test-steps">
          <thead>
            <tr>
              <th>{{ $t('devices.selfTest.col.step') }}</th><th class="num">{{ $t('devices.selfTest.col.sent') }}</th>
              <th class="num">{{ $t('devices.selfTest.col.measured') }}</th>
              <th class="num">{{ $t('devices.selfTest.col.reaction') }}</th><th>{{ $t('devices.selfTest.col.result') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in run.steps" :key="s.key" :data-step="s.key">
              <td>{{ backendText(s.label) }}</td>
              <td class="num">{{ signed(s.setpoint_w ?? s.target_w) }}</td>
              <td class="num">{{ signed(s.status === 'running' ? s.latest_w : s.measured_w) }}</td>
              <td class="num">{{ reaction(s.reaction_s) }}</td>
              <td>
                <span :class="STEP_CLASSES[s.status]">{{ STEP_TITLES[s.status] ?? s.status }}</span>
                <span v-if="s.message && s.status !== 'passed'" class="link-row-sub step-msg">{{ backendText(s.message) }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </div>
</template>

<style scoped>
.self-test-when { font-size: .875rem; margin: .5rem 0; }
.switch-ok { margin: .4rem 0; }
.step-msg { display: block; white-space: normal; }
.muted { color: var(--muted-foreground); }
</style>
