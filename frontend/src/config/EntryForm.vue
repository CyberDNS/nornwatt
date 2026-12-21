<script setup lang="ts">
import type { CollectionSchema, ConfigEntry } from '../api'
import { computed, reactive } from 'vue'
import FormShell from './FormShell.vue'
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
const emit = defineEmits<{ done: [message: string], cancel: [] }>()

const cfg = useConfig()
const isNew = props.entry == null
const form = reactive<{ id: string, flat: Flat }>({
  id: props.entry?.id ?? '',
  // PluginEditor edits the flat mapping written to config.yaml.
  flat: props.entry ? { type: props.entry.type, ...clone(props.entry.settings) } : { ...(props.initial ?? {}) },
})
const singular = props.collection.name === 'tariffs' && form.flat.direction === 'export'
  ? 'feed-in tariff' : props.collection.plugin_kind
const idProblem = computed(() => {
  if (!isNew || !form.id) return null
  if (!/^[a-z][a-z0-9_]*$/.test(form.id)) return 'Lower-case letters, digits and "_", starting with a letter.'
  if (cfg.file.value?.[props.collection.name].some(e => e.id === form.id)) return 'This id is already used.'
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
  if (await state.save()) emit('done', `${singular} ${form.id} ${isNew ? 'added' : 'saved'} and applied.`)
}
async function remove() {
  if (await state.remove()) emit('done', `${singular} ${form.id} removed.`)
}
</script>

<template>
  <FormShell :title="isNew ? 'New ' + singular : form.id" :form="state" :removable="!isNew"
             :save-label="isNew ? 'Add ' + singular : 'Save and apply'"
             :remove-hint="'Remove ' + form.id + ' from config.yaml?'"
             @save="save" @remove="remove" @cancel="$emit('cancel')">
    <section>
      <div class="cfg-grid">
        <div class="cfg-field">
          <label class="cfg-label"><span class="cfg-name">ID<span class="cfg-req">*</span></span>
            <input type="text" v-model.trim="form.id" :disabled="!isNew" autocapitalize="off" spellcheck="false" />
          </label>
          <div v-if="idProblem" class="ev-error">{{ idProblem }}</div>
          <div v-else class="cfg-hint">{{ isNew ? 'Other parts of the configuration refer to it by this id.' : 'Cannot be changed.' }}</div>
        </div>
      </div>
      <PluginEditor :kind="collection.plugin_kind" :scope="collection.scope" :common="collection.common"
                    :model-value="form.flat" @update:model-value="form.flat = $event ?? {}" />
    </section>
  </FormShell>
</template>
