<script setup lang="ts">
import InfoHint from '../InfoHint.vue'
import { computed, onMounted, ref } from 'vue'
import type { ControlMode } from '../../api'
import { fetchSelfTest, setDeviceControl } from '../../api'
import { Switch } from '@/components/ui/switch'
import { useProjectedSavings } from '../../composables/useProjectedSavings'
import { fmtDate } from '../../lib/format'
import { fmtMoney } from '../../lib/money'
import { handOverNote } from '../../lib/selfTest'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'

// Observe mode (issue #134): whether Nornwatt controls this device or
// only observes it, with a switch to change it and, while observing, what
// control would have saved so far (simulated).
const props = defineProps<{
  deviceId: string
  /** 'observe' | 'active' */
  control: string
  /** The savings group of the device: "batteries", a charger id, a device id. */
  group: string
  /** Label of the controlled device when the page is another one's (the
   *  plug of a thermal load, a car at its charger). */
  via?: string
}>()
const emit = defineEmits<{ changed: [] }>()

const { projected, load, ofGroup } = useProjectedSavings()
onMounted(load)

const observing = computed(() => props.control === 'observe')
const asking = ref<ControlMode | null>(null)   // the mode waiting for confirmation
const saving = ref(false)
const errors = ref<string[]>([])
// Handing over: what the last self-test says (untested, failed).
const testNote = ref<string | null>(null)

const projectedSaving = computed(() => ofGroup(props.group))
const since = computed(() => projected.value?.since
  ? fmtDate(projected.value.since) : null)
const money = (v: number) => fmtMoney(v, true)
const switchLabel = computed(() => (props.via
  ? t('devices.controlPanel.letControlVia', { device: props.via })
  : t('devices.controlPanel.letControl')))

async function ask(on: boolean) {
  errors.value = []
  testNote.value = null
  asking.value = on ? 'active' : 'observe'
  if (on) {
    try {
      testNote.value = handOverNote(await fetchSelfTest(props.deviceId))
    } catch { /* hand over without the note */ }
  }
}
async function confirm() {
  if (!asking.value) return
  saving.value = true
  const res = await setDeviceControl(props.deviceId, asking.value)
  saving.value = false
  if (!res.ok) { errors.value = res.errors; return }
  asking.value = null
  emit('changed')
}
</script>

<template>
  <div class="full panel device-control" data-testid="device-control">
    <div class="panel-head">
      <h2>{{ $t('devices.controlPanel.title') }}<template v-if="via"> · {{ via }}</template></h2>
      <span class="pill" :class="observing ? 'pill-off' : 'pill-ok'" data-testid="control-chip">
        {{ observing ? $t('devices.badge.observing') : $t('devices.controlPanel.controlling') }}
      </span>
      <InfoHint>
        <p v-if="via">{{ $t('devices.controlPanel.through', { device: via }) }}</p>
        <p>{{ observing ? $t('devices.controlPanel.observingHint') : $t('devices.controlPanel.controllingHint') }}</p>
      </InfoHint>
      <span class="ev-actions-spacer" />
      <label class="flex items-center gap-2 text-sm">
        <Switch
          :model-value="!observing" :disabled="saving || asking != null"
          :aria-label="switchLabel"
          data-testid="control-switch"
          @update:model-value="ask($event)"
        />
        {{ switchLabel }}
      </label>
    </div>

    <p v-if="observing && projectedSaving != null" class="panel-hint">
      <i18n-t keypath="devices.controlPanel.wouldHaveSaved" scope="global">
        <template #amount><b data-testid="projected-saving">{{ money(projectedSaving) }}</b></template>
        <template #since>{{ since }}</template>
      </i18n-t>
    </p>

    <div v-if="asking" class="confirm" role="alertdialog" data-testid="control-confirm">
      <p v-if="asking === 'active'">{{ $t('devices.controlPanel.confirmActive') }}</p>
      <p v-else>{{ $t('devices.controlPanel.confirmObserve') }}</p>
      <p v-if="asking === 'active' && testNote" class="test-note" data-testid="control-test-note">
        {{ testNote }}
      </p>
      <ul v-if="errors.length" class="ev-error">
        <li v-for="e in errors" :key="e">{{ backendText(e) }}</li>
      </ul>
      <div class="flex gap-2">
        <button type="button" class="btn btn-primary" :disabled="saving" data-testid="control-confirm-ok" @click="confirm">
          {{ saving ? $t('devices.actions.saving') : asking === 'active' ? $t('devices.controlPanel.startControlling') : $t('devices.controlPanel.onlyObserve') }}
        </button>
        <button type="button" class="btn btn-neutral" :disabled="saving" @click="asking = null">{{ $t('devices.actions.cancel') }}</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.confirm { margin-top: .75rem; display: flex; flex-direction: column; gap: .6rem; font-size: .875rem; }
.test-note { color: var(--warning, inherit); font-weight: 500; }
</style>
