<script setup lang="ts">
import { computed, ref } from 'vue'
import { useConfig } from '../useConfig'
import { setConfigSecret } from '../../api'
import { t } from '../../i18n'
import { valueOf } from './dom'

// A password or token.  The config only holds the *name* of an entry in
// secrets.yaml (`!secret name`); the value is typed here once, sent to the
// server and never shown again.  Pick an existing secret, create one, or
// replace the value of the selected one.
type SecretValue = { '!secret'?: string, '!hidden'?: boolean }

const props = withDefaults(defineProps<{
  /** { '!secret': name } | { '!hidden': true } | undefined */
  modelValue?: unknown
  /** The name proposed for a new secret. */
  suggest?: string
  ariaLabel?: string | null
}>(), { modelValue: undefined, suggest: '', ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: SecretValue | undefined] }>()

const cfg = useConfig()
const value = computed(() => (props.modelValue && typeof props.modelValue === 'object' ? props.modelValue as SecretValue : null))
const hidden = computed(() => !!value.value?.['!hidden'])
const name = computed(() => value.value?.['!secret'] ?? '')
const known = computed(() => cfg.secrets.value.find(s => s.name === name.value) ?? null)

const mode = ref<null | 'new' | 'replace'>(null)
const newName = ref('')
const newValue = ref('')
const busy = ref(false)
const error = ref<string | null>(null)

function choose(v: string) {
  if (v === '+new') { mode.value = 'new'; newName.value = props.suggest; newValue.value = ''; error.value = null; return }
  mode.value = null
  emit('update:modelValue', v ? { '!secret': v } : undefined)
}
async function submit() {
  const target = mode.value === 'new' ? newName.value.trim() : name.value
  if (!target || !newValue.value) { error.value = t('settings.secrets.needed'); return }
  if (mode.value === 'new' && cfg.secrets.value.some(s => s.name === target && s.defined)) {
    error.value = t('settings.secrets.exists'); return
  }
  busy.value = true
  const res = await setConfigSecret(target, newValue.value)
  busy.value = false
  if (!res.ok) { error.value = res.errors.join(' · '); return }
  newValue.value = ''
  await cfg.load()
  if (mode.value === 'new') emit('update:modelValue', { '!secret': target })
  mode.value = null
  error.value = null
}
</script>

<template>
  <div class="cfg-secret">
    <div class="cfg-secret-row">
      <span v-if="hidden" class="pill pill-warn" :title="$t('settings.secrets.inFileHint')">{{ $t('settings.secrets.inFile') }}</span>
      <select :value="mode === 'new' ? '+new' : name" :aria-label="ariaLabel ?? undefined" @change="choose(valueOf($event))">
        <option value="">{{ hidden ? $t('settings.secrets.keep') : $t('settings.none') }}</option>
        <option v-for="s in cfg.secrets.value" :key="s.name" :value="s.name">🔑 {{ s.defined ? s.name : $t('settings.secrets.missingName', { name: s.name }) }}</option>
        <option value="+new">{{ $t('settings.secrets.newOption') }}</option>
      </select>
      <button v-if="name && known?.defined && !mode" type="button" class="btn btn-neutral cfg-mini"
              @click="mode = 'replace'; newValue = ''; error = null">{{ $t('settings.secrets.change') }}</button>
      <button v-else-if="name && !mode" type="button" class="btn btn-neutral cfg-mini"
              @click="mode = 'replace'; newValue = ''; error = null">{{ $t('settings.secrets.set') }}</button>
    </div>
    <div v-if="mode" class="cfg-secret-new">
      <input v-if="mode === 'new'" type="text" v-model="newName" :placeholder="$t('settings.secrets.namePlaceholder')"
             autocapitalize="off" spellcheck="false" :aria-label="$t('settings.secrets.name')" />
      <input type="password" v-model="newValue" :placeholder="mode === 'new' ? $t('settings.secrets.valuePlaceholder') : $t('settings.secrets.newValuePlaceholder', { name })"
             autocomplete="new-password" :aria-label="$t('settings.secrets.value')" @keydown.enter.prevent="submit" />
      <button type="button" class="btn btn-primary cfg-mini" :disabled="busy" @click="submit">{{ busy ? $t('settings.secrets.saving') : $t('settings.secrets.save') }}</button>
      <button type="button" class="btn btn-neutral cfg-mini" :disabled="busy" @click="mode = null">{{ $t('settings.actions.cancel') }}</button>
    </div>
    <div v-if="error" class="ev-error">{{ error }}</div>
    <div v-else-if="mode" class="cfg-hint">{{ $t('settings.secrets.stored') }}</div>
    <div v-else-if="hidden" class="cfg-hint">{{ $t('settings.secrets.moveOut') }}</div>
  </div>
</template>
