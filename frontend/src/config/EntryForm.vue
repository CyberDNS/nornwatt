<script setup lang="ts">
import type { CollectionSchema, ConfigEntry } from '../api'
import { computed, reactive } from 'vue'
import { t } from '../i18n'
import FormShell from './FormShell.vue'
import { type Notice, notice } from './notice'
import { useConfig, useConfigForm, clone } from './useConfig'

// Form for one entry of a plugin-configured section (a tariff, a forecast).
type Flat = Record<string, unknown> & { type?: string | null, direction?: string }

const props = withDefaults(defineProps<{
  /** schema.collections[n] */
  collection: CollectionSchema
  /** { id, type, settings } or null = new */
  entry?: ConfigEntry | null
  /** A new entry's first settings (e.g. { direction }). */
  initial?: Record<string, unknown> | null
}>(), { entry: null, initial: null })
const emit = defineEmits<{ done: [message: Notice], cancel: [] }>()

const cfg = useConfig()
const isNew = props.entry == null
const form = reactive<{ id: string, flat: Flat }>({
  id: props.entry?.id ?? '',
  // PluginEditor edits the flat mapping written to config.yaml.
  flat: props.entry ? { type: props.entry.type, ...clone(props.entry.settings) } : { ...(props.initial ?? {}) },
})
// What one entry is: its texts are settings.entry.<kind>.*.
const kind = props.collection.name === 'tariffs' && form.flat.direction === 'export'
  ? 'feedIn' : props.collection.plugin_kind === 'tariff' ? 'tariff' : 'forecast'
const idProblem = computed(() => {
  if (!isNew || !form.id) return null
  if (!/^[a-z][a-z0-9_]*$/.test(form.id)) return t('settings.id.pattern')
  if (cfg.file.value?.[props.collection.name].some(e => e.id === form.id)) return t('settings.id.used')
  return null
})
const value = () => {
  const { type, ...settings } = form.flat ?? {}
  return { type, settings }
}
const state = useConfigForm({
  kind: props.collection.name, id: () => form.id, value, create: isNew, watchSource: form,
  ready: () => !!form.id && !!form.flat?.type && !idProblem.value,
})
if (!isNew) state.check()
async function save() {
  if (!await state.save()) return
  const id = form.id
  emit('done', isNew
    ? notice(t(`settings.entry.${kind}.added`, { id }), t(`settings.entry.${kind}.addedSaved`, { id }))
    : notice(t(`settings.entry.${kind}.saved`, { id }), t(`settings.entry.${kind}.savedSaved`, { id })))
}
async function remove() {
  if (await state.remove()) emit('done', notice(t(`settings.entry.${kind}.removed`, { id: form.id })))
}
</script>

<template>
  <FormShell :title="isNew ? $t(`settings.entry.${kind}.new`) : form.id" :form="state" :removable="!isNew"
             :save-label="isNew ? $t(`settings.entry.${kind}.add`) : $t('settings.actions.saveAndApply')"
             :remove-hint="$t('settings.entry.removeHint', { id: form.id })"
             @save="save" @remove="remove" @cancel="$emit('cancel')">
    <section>
      <div class="cfg-grid">
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">{{ $t('settings.id.label') }}<span class="cfg-req">*</span></span>
            <input type="text" v-model.trim="form.id" :disabled="!isNew" autocapitalize="off" spellcheck="false" />
          </label>
          <div v-if="idProblem" class="ev-error">{{ idProblem }}</div>
          <div v-else class="cfg-hint">{{ isNew ? $t('settings.entry.idHintNew') : $t('settings.entry.idHint') }}</div>
        </div>
      </div>
      <PluginEditor :kind="collection.plugin_kind" :scope="collection.scope" :common="collection.common"
                    :model-value="form.flat" @update:model-value="form.flat = $event ?? {}" />
    </section>
  </FormShell>
</template>
