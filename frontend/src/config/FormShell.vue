<script setup lang="ts">
import type { ConfigForm } from './useConfig'
import { ref } from 'vue'
import { backendText } from '../i18n/backend'

// The frame every config form shares: title, the form body (default slot),
// the list of problems reported by the server, and the action bar with save
// and — for existing entries — remove with confirmation.
withDefaults(defineProps<{
  title: string
  /** From useConfigForm(). */
  form: ConfigForm
  /** Default: "Save and apply". */
  saveLabel?: string
  readOnly?: boolean
  removable?: boolean
  removeHint?: string
  cancelable?: boolean
  dirty?: boolean
  /** What still has to be filled in (a new entry), shown next to the save button. */
  missing?: string
  /** Keep the action bar in view (single form per page). */
  sticky?: boolean
}>(), { saveLabel: '', readOnly: false, removable: false, removeHint: '', cancelable: true, dirty: true, missing: '', sticky: true })
defineEmits<{ save: [], remove: [], cancel: [] }>()

const confirming = ref(false)
</script>

<template>
  <form class="panel cfg-form" @submit.prevent="$emit('save')">
    <div v-if="title || cancelable" class="cfg-form-head">
      <h2>{{ title }}</h2>
      <button v-if="cancelable" type="button" class="btn btn-neutral" @click="$emit('cancel')">{{ readOnly || !dirty ? $t('settings.actions.back') : $t('settings.actions.cancel') }}</button>
    </div>
    <slot name="note" />
    <fieldset :disabled="readOnly || form.busy.value">
      <slot />
    </fieldset>

    <ul v-if="form.errors.value.length" class="cfg-errors" role="alert">
      <li v-for="e in form.errors.value" :key="e">{{ backendText(e) }}</li>
    </ul>

    <div v-if="!readOnly" :class="['cfg-actions', { 'cfg-sticky': sticky }]">
      <button type="submit" class="btn btn-primary" :disabled="!form.canSave.value || !dirty">
        {{ form.busy.value ? $t('settings.actions.applying') : (saveLabel || $t('settings.actions.saveAndApply')) }}
      </button>
      <span v-if="form.busy.value" class="cfg-hint">{{ $t('settings.actions.writing') }}</span>
      <span v-else-if="missing" class="cfg-hint" data-testid="form-missing">{{ missing }}</span>
      <span v-else-if="!dirty" class="cfg-hint">{{ $t('settings.actions.noChanges') }}</span>
      <span v-else-if="form.valid.value" class="cfg-ok">{{ $t('settings.actions.valid') }}</span>
      <span class="ev-actions-spacer"></span>
      <template v-if="removable">
        <button v-if="!confirming" type="button" class="btn btn-danger" :disabled="form.busy.value" @click="confirming = true">{{ $t('settings.actions.remove') }}</button>
        <template v-else>
          <span class="cfg-hint">{{ removeHint || $t('settings.actions.removeConfirm') }}</span>
          <button type="button" class="btn btn-danger" :disabled="form.busy.value" @click="confirming = false; $emit('remove')">{{ $t('settings.actions.yesRemove') }}</button>
          <button type="button" class="btn btn-neutral" :disabled="form.busy.value" @click="confirming = false">{{ $t('settings.actions.keep') }}</button>
        </template>
      </template>
    </div>
  </form>
</template>
