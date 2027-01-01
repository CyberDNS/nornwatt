<script setup lang="ts">
// "Change ID" in a device's expert settings: the new id, what moves with it,
// and the change itself (config.yaml and the stored data, all or nothing).
import { computed, ref } from 'vue'
import { fetchDeviceData, renameDevice, type DeviceData } from '../api'
import { t } from '../i18n'
import { idChangeProblem, movedKinds } from './deviceId'
import { useConfig } from './useConfig'

const props = defineProps<{ deviceId: string, disabled?: boolean }>()
const emit = defineEmits<{ done: [newId: string] }>()

const cfg = useConfig()
const editing = ref(false)
const newId = ref('')
const data = ref<DeviceData | null>(null)
const errors = ref<string[]>([])
const busy = ref(false)

const problem = computed(() => {
  const key = newId.value ? idChangeProblem(newId.value, props.deviceId, cfg.devices.value.map(d => d.id)) : null
  return key && t(`settings.idChange.problem.${key}`)
})
const moves = computed(() => movedKinds(data.value?.kinds ?? []).map(k => t(`settings.idChange.kind.${k}`)))

async function start() {
  editing.value = true
  newId.value = ''
  errors.value = []
  data.value = null
  try { data.value = await fetchDeviceData(props.deviceId) } catch { data.value = { device_id: props.deviceId, kinds: [], home_assistant: props.deviceId } }
}
// Whether the configuration now running has *next* instead of *old*.
async function renamedOnServer(old: string, next: string): Promise<boolean> {
  try { await cfg.load() } catch { return false }
  const ids = cfg.devices.value.map(d => d.id)
  return ids.includes(next) && !ids.includes(old)
}
async function confirm() {
  if (!newId.value || problem.value || busy.value) return
  const old = props.deviceId, next = newId.value
  busy.value = true
  errors.value = []
  try {
    const res = await renameDevice(old, next, cfg.file.value?.revision)
    // Without an answer (the connection dropped) the change may still have
    // been made: the running configuration says which, not the lost answer.
    const done = res.ok ? (await cfg.load(), true) : res.status === undefined && await renamedOnServer(old, next)
    if (!done) { errors.value = res.errors; return }
    editing.value = false
    emit('done', next)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="cfg-field cfg-wide" data-testid="change-id">
    <div v-if="!editing" class="cfg-label"><span class="cfg-name">{{ $t('settings.id.label') }}</span></div>
    <div v-if="!editing" class="cfg-idline">
      <code class="cfg-key">{{ deviceId }}</code>
      <button type="button" class="btn btn-neutral" :disabled="disabled" @click="start">{{ $t('settings.idChange.open') }}</button>
    </div>
    <div v-else class="cfg-idchange">
      <label class="cfg-label"><span class="cfg-name">{{ $t('settings.idChange.newId') }}</span>
        <input type="text" v-model.trim="newId" :placeholder="deviceId" autocapitalize="off" spellcheck="false"
               :aria-invalid="!!problem" @keydown.enter.prevent="confirm" />
      </label>
      <div v-if="problem" class="ev-error">{{ problem }}</div>
      <p class="cfg-note">
        <template v-if="data === null">{{ $t('settings.idChange.looking') }}</template>
        <template v-else-if="moves.length">{{ $t('settings.idChange.moves', { list: moves.join(', ') }) }}</template>
        <template v-else>{{ $t('settings.idChange.nothing') }}</template>
        {{ $t('settings.idChange.references') }}
        {{ $t('settings.idChange.entities') }}
      </p>
      <div v-for="e in errors" :key="e" class="ev-error" role="alert">{{ e }}</div>
      <div class="cfg-idline">
        <button type="button" class="btn btn-primary" :disabled="!newId || !!problem || busy" @click="confirm">
          {{ busy ? $t('settings.idChange.busy') : $t('settings.idChange.confirm', { id: newId || '…' }) }}
        </button>
        <button type="button" class="btn btn-neutral" :disabled="busy" @click="editing = false">{{ $t('settings.actions.cancel') }}</button>
      </div>
    </div>
  </div>
</template>
