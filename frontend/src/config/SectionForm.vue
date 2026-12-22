<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import FormShell from './FormShell.vue'
import { type Notice, notice } from './notice'
import { useConfig, useConfigForm, clone } from './useConfig'

// Form for one settings section of config.yaml (backends, optimizer, …).
const props = defineProps<{ name: string }>()
const emit = defineEmits<{ notice: [message: Notice | null] }>()

const cfg = useConfig()
// The page only shows the form once the schema and the file are there.
const section = computed(() => cfg.schema.value!.sections.find(s => s.name === props.name)!)
const stored = computed(() => cfg.file.value?.sections[props.name] ?? {})
const values = ref<Record<string, unknown>>(clone(stored.value))
// Follow the file when this section changes underneath (another form
// saved, reload) — not on every re-read of the file: creating a secret
// from this form re-reads it, and must not drop what was typed so far.
watch(() => JSON.stringify(stored.value), () => { values.value = clone(stored.value) })
const dirty = computed(() => JSON.stringify(values.value ?? {}) !== JSON.stringify(stored.value))

const state = useConfigForm({
  kind: 'section', id: () => props.name, value: () => values.value ?? {}, watchSource: values,
  ready: () => dirty.value,
})
async function save() {
  const res = await state.save()
  if (!res) return
  const restart = res.restart_required ?? []
  const title = backendText(section.value.title)
  const names = restart.join(', ')
  emit('notice', restart.length
    ? notice(t('settings.notice.sectionRestart', { title, names }), t('settings.notice.sectionRestartSaved', { title, names }))
    : notice(t('settings.notice.section', { title }), t('settings.notice.sectionSaved', { title })))
}
// The add-on's own Home Assistant, used while backends.homeassistant is empty.
const supervisorHa = computed(() => props.name === 'backends'
  && cfg.file.value?.configuration?.homeassistant?.source === 'supervisor')
</script>

<template>
  <FormShell :title="backendText(section.title)" :form="state" :cancelable="false" :sticky="false" :dirty="dirty" @save="save">
    <template #note>
      <p v-if="section.description" class="cfg-note">{{ backendText(section.description) }}</p>
      <p v-if="supervisorHa" class="cfg-notice" data-testid="ha-supervisor">
        {{ $t('settings.section.supervisorHa') }}
      </p>
    </template>
    <SchemaForm :specs="section.fields" :model-value="values" extras @update:model-value="values = $event ?? {}" />
  </FormShell>
</template>
