<script setup lang="ts">
import type { ParamSpec } from '../api'
import { computed, ref, watch } from 'vue'
import { t } from '../i18n'
import FormShell from './FormShell.vue'
import { type Notice, notice } from './notice'
import { useConfig, useConfigForm, clone } from './useConfig'

// One connection (an entry of `backends:`): its state, and its form on request.
const props = defineProps<{
  name: 'homeassistant' | 'mqtt' | 'ocpp'
  spec: ParamSpec
  title: string
  hint: string
  /** The devices that cannot work without it. */
  neededBy: string[]
}>()
const emit = defineEmits<{ notice: [message: Notice | null] }>()

type Values = Record<string, unknown>
const cfg = useConfig()
const section = computed(() => cfg.file.value?.sections.backends ?? {})
const stored = computed(() => section.value[props.name] as Values | undefined)
const own = computed(() => stored.value != null)
// The add-on's own Home Assistant, used while none is entered.
const automatic = computed(() => props.name === 'homeassistant'
  && cfg.file.value?.configuration?.homeassistant?.source === 'supervisor')

const open = ref(false)
// A setting with a default is filled in, so an entry of defaults only is saved too.
const initial = (): Values => clone(stored.value) ?? (props.name === 'ocpp' ? { port: props.spec.fields?.port?.default } : {})
const values = ref<Values>(initial())
const reset = () => { values.value = initial() }
watch(() => JSON.stringify(stored.value), reset)
const dirty = computed(() => JSON.stringify(values.value) !== JSON.stringify(stored.value ?? {}))

const removing = ref(false)
const form = useConfigForm({
  kind: 'section', id: () => 'backends', watchSource: values, ready: () => dirty.value || removing.value,
  value: () => {
    const { [props.name]: _, ...others } = section.value
    return removing.value ? others : { ...others, [props.name]: values.value }
  },
})

const state = computed<{ text: string, tone: string }>(() => {
  const up = cfg.file.value?.connections?.[props.name]
  if (up === false) return { text: t('settings.connections.disconnected'), tone: 'down' }
  if (automatic.value) return { text: t('settings.connections.automatic'), tone: 'up' }
  if (up) return { text: t('settings.connections.connected'), tone: 'up' }
  if (own.value) return { text: t('settings.connections.configured'), tone: 'up' }
  return { text: t('settings.connections.notSetUp'), tone: props.neededBy.length ? 'down' : 'off' }
})
const missing = computed(() => !own.value && !automatic.value && props.neededBy.length > 0)

function toggle() { reset(); open.value = !open.value }
async function save() {
  if (!await form.save()) return
  open.value = false
  emit('notice', notice(t('settings.connections.saved', { title: props.title }), t('settings.connections.savedWaiting', { title: props.title })))
}
async function remove() {
  removing.value = true
  const done = await form.save()
  removing.value = false
  if (!done) return
  open.value = false
  emit('notice', notice(t('settings.connections.removed', { title: props.title })))
}
</script>

<template>
  <div class="panel cfg-conn" role="group" :aria-label="title" :data-testid="'connection-' + name">
    <div class="cfg-conn-head">
      <div class="cfg-conn-text">
        <h2>{{ title }}</h2>
        <span class="cfg-conn-state" :class="'is-' + state.tone" data-testid="connection-state">{{ state.text }}</span>
      </div>
      <button v-if="!automatic" type="button" class="btn" :class="missing ? 'btn-primary' : 'btn-neutral'" :aria-expanded="open" @click="toggle">
        {{ open ? $t('settings.connections.close') : own ? $t('settings.connections.edit') : $t('settings.connections.setUp') }}</button>
    </div>
    <p class="cfg-note">{{ automatic ? $t('settings.connections.homeassistant.automatic') : hint }}</p>
    <p v-if="missing" class="cfg-conn-missing">{{ $t('settings.connections.missing', { names: neededBy.join(', ') }) }}</p>
    <button v-if="automatic" type="button" class="cfg-entity-all" :aria-expanded="open" @click="toggle">
      {{ open ? $t('settings.connections.close') : $t('settings.connections.otherHomeAssistant') }}</button>
    <FormShell v-if="open" class="cfg-conn-form" :title="''" :form="form" :dirty="dirty" :sticky="false" :cancelable="false"
               :removable="own" :remove-hint="$t('settings.connections.removeConfirm')" @save="save" @remove="remove">
      <template v-if="automatic" #note><p class="cfg-note">{{ $t('settings.connections.otherHomeAssistantHint') }}</p></template>
      <SchemaForm :specs="spec.fields ?? {}" :model-value="values" extras @update:model-value="values = $event ?? {}" />
    </FormShell>
  </div>
</template>
