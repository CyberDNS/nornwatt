<script setup lang="ts">
import type { SelfTestInfo, SelfTestRun } from '../../lib/selfTest'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { fetchSelfTest, startSelfTest, stopSelfTest } from '../../api'
import { fmtDateTime, fmtPower } from '../../lib/format'
import { KIND_TEXT, RESULT_PILLS, RESULT_TITLES, STEP_CLASSES, STEP_TITLES } from '../../lib/selfTest'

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
</script>

<template>
  <div v-if="info?.available" class="full panel" data-testid="self-test">
    <div class="panel-head">
      <h2>Self-test</h2>
      <span v-if="running" class="pill pill-warn" data-testid="self-test-result">Running</span>
      <span v-else-if="run?.result" class="pill" :class="RESULT_PILLS[run.result]" data-testid="self-test-result">
        {{ RESULT_TITLES[run.result] ?? run.result }}
      </span>
      <span v-else class="pill pill-off" data-testid="self-test-result">Not tested yet</span>
      <span class="ev-actions-spacer" />
      <button
        v-if="running" type="button" class="btn btn-neutral" :disabled="busy"
        data-testid="self-test-stop" @click="stop"
      >
        Stop
      </button>
      <button
        v-else type="button" class="btn btn-primary" :disabled="busy || (kind === 'thermal_load' && !switchOk)"
        data-testid="self-test-start" @click="start"
      >
        {{ busy ? 'Starting…' : run ? 'Test again' : 'Start self-test' }}
      </button>
    </div>

    <p class="panel-hint">
      Checks that the device follows what Nornwatt sends, before you hand it over: Nornwatt sends each
      command, watches the measured power and hands the device back to its own logic afterwards.
      <template v-if="kind">{{ KIND_TEXT[kind] }}</template>
      It takes a few minutes; the grid connection limit and the power charges still apply.
    </p>
    <label v-if="kind === 'thermal_load' && !running" class="flex items-center gap-2 text-sm switch-ok">
      <input v-model="switchOk" type="checkbox" data-testid="self-test-switch-ok">
      The device may be switched on and off for the test
    </label>

    <ul v-if="errors.length" class="ev-error">
      <li v-for="e in errors" :key="e">{{ e }}</li>
    </ul>

    <template v-if="run">
      <p class="self-test-when" data-testid="self-test-summary">
        <template v-if="running">Started {{ fmtDateTime(run.started_at) }}.</template>
        <template v-else>
          {{ fmtDateTime(run.finished_at ?? run.started_at) }}: {{ run.message }}
        </template>
      </p>
      <div class="table-scroll">
        <table data-testid="self-test-steps">
          <thead>
            <tr>
              <th>Step</th><th class="num">Sent</th><th class="num">Measured</th>
              <th class="num">Reaction</th><th>Result</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in run.steps" :key="s.key" :data-step="s.key">
              <td>{{ s.label }}</td>
              <td class="num">{{ signed(s.setpoint_w ?? s.target_w) }}</td>
              <td class="num">{{ signed(s.status === 'running' ? s.latest_w : s.measured_w) }}</td>
              <td class="num">{{ s.reaction_s == null ? '—' : `${Math.round(s.reaction_s)} s` }}</td>
              <td>
                <span :class="STEP_CLASSES[s.status]">{{ STEP_TITLES[s.status] ?? s.status }}</span>
                <span v-if="s.message && s.status !== 'passed'" class="link-row-sub step-msg">{{ s.message }}</span>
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
