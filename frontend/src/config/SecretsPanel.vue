<script setup lang="ts">
import { ref } from 'vue'
import { useConfig } from './useConfig'
import { setConfigSecret, deleteConfigSecret } from '../api'
import { t } from '../i18n'
import { type Notice, notice } from './notice'

// secrets.yaml: names, where each is used, and setting / replacing / removing
// values.  Values are write-only — they never come back from the server.
const emit = defineEmits<{ notice: [message: Notice | null] }>()

const cfg = useConfig()
/** The name being set, or '+new'. */
const editing = ref<string | null>(null)
/** The name whose removal is being confirmed. */
const confirming = ref<string | null>(null)
const newName = ref('')
const value = ref('')
const busy = ref(false)
const error = ref<string | null>(null)

function start(name: string) { editing.value = name; newName.value = ''; value.value = ''; error.value = null; confirming.value = null }
async function submit() {
  const name = editing.value === '+new' ? newName.value.trim() : editing.value
  if (!name || !value.value) { error.value = t('settings.secrets.needed'); return }
  busy.value = true
  const res = await setConfigSecret(name, value.value)
  busy.value = false
  if (!res.ok) { error.value = res.errors.join(' · '); return }
  editing.value = null
  value.value = ''
  await cfg.load()
  emit('notice', notice(t('settings.secrets.saved', { name })))
}
async function remove(name: string) {
  busy.value = true
  const res = await deleteConfigSecret(name)
  busy.value = false
  confirming.value = null
  if (!res.ok) { error.value = res.errors.join(' · '); return }
  await cfg.load()
  emit('notice', notice(t('settings.secrets.removed', { name })))
}
</script>

<template>
  <div>
    <div class="cfg-toolbar">
      <span class="cfg-hint">{{ $t('settings.secrets.hint') }}</span>
      <span class="ev-actions-spacer"></span>
      <button class="btn btn-primary" @click="start('+new')">{{ $t('settings.secrets.add') }}</button>
    </div>
    <div v-if="error" class="cfg-errors" role="alert">{{ error }}</div>

    <form v-if="editing" class="panel full cfg-secret-form" @submit.prevent="submit">
      <h2>{{ editing === '+new' ? $t('settings.secrets.new') : $t('settings.secrets.newValueFor', { name: editing }) }}</h2>
      <div class="cfg-secret-new">
        <input v-if="editing === '+new'" type="text" v-model="newName" :placeholder="$t('settings.secrets.namePlaceholder')"
               autocapitalize="off" spellcheck="false" :aria-label="$t('settings.secrets.name')" />
        <input type="password" v-model="value" :placeholder="$t('settings.secrets.valuePlaceholder')" autocomplete="new-password" :aria-label="$t('settings.secrets.value')" />
        <button type="submit" class="btn btn-primary" :disabled="busy">{{ busy ? $t('settings.secrets.saving') : $t('settings.secrets.save') }}</button>
        <button type="button" class="btn btn-neutral" :disabled="busy" @click="editing = null">{{ $t('settings.actions.cancel') }}</button>
      </div>
      <div class="cfg-hint">{{ $t('settings.secrets.reapplied') }}</div>
    </form>

    <div class="panel full">
      <div class="cfg-list">
        <div v-for="s in cfg.secrets.value" :key="s.name" class="cfg-row cfg-row-static">
          <span class="cfg-row-main"><span class="dev-label">🔑 {{ s.name }}</span></span>
          <span class="cfg-row-meta">
            <span v-if="!s.defined" class="pill pill-off">{{ $t('settings.secrets.missing') }}</span>
            <span v-if="s.from_env" class="pill pill-warn" :title="$t('settings.secrets.fromEnvHint')">{{ $t('settings.secrets.fromEnv') }}</span>
            <span v-if="!s.used_by.length" class="cfg-link">{{ $t('settings.secrets.unused') }}</span>
            <span v-for="u in s.used_by" :key="u" class="cfg-link">{{ u }}</span>
          </span>
          <span class="cfg-row-actions">
            <template v-if="confirming === s.name">
              <button class="btn btn-danger cfg-mini" :disabled="busy" @click="remove(s.name)">{{ $t('settings.actions.yesRemove') }}</button>
              <button class="btn btn-neutral cfg-mini" @click="confirming = null">{{ $t('settings.actions.keep') }}</button>
            </template>
            <template v-else>
              <button class="btn btn-neutral cfg-mini" @click="start(s.name)">{{ s.defined ? $t('settings.secrets.change') : $t('settings.secrets.set') }}</button>
              <button v-if="s.defined && !s.used_by.length" class="btn btn-danger cfg-mini" @click="confirming = s.name">{{ $t('settings.actions.remove') }}</button>
            </template>
          </span>
        </div>
        <div v-if="!cfg.secrets.value.length" class="cfg-hint" style="padding:8px 6px">{{ $t('settings.secrets.empty') }}</div>
      </div>
    </div>
  </div>
</template>
