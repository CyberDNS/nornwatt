<script setup lang="ts">
import { ref, watch } from 'vue'
import { readableError } from '../../api'
import { t } from '../../i18n'
import { valueOf } from './dom'

// Raw editor (JSON text) for values that have no dedicated editor.
const props = withDefaults(defineProps<{
  kind?: 'dict' | 'list' | 'any' | string
  modelValue?: unknown
  ariaLabel?: string | null
}>(), { kind: 'dict', modelValue: undefined, ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const text = ref('')
const error = ref<string | null>(null)
const pretty = (v: unknown) => (v == null ? '' : JSON.stringify(v, null, 1))
watch(() => props.modelValue, (v) => {
  let current: unknown
  try { current = text.value.trim() ? JSON.parse(text.value) : undefined } catch { return }
  if (JSON.stringify(current) !== JSON.stringify(v ?? undefined)) text.value = pretty(v)
}, { immediate: true })
function onInput(raw: string) {
  text.value = raw
  if (!raw.trim()) { error.value = null; emit('update:modelValue', undefined); return }
  try {
    const v: unknown = JSON.parse(raw)
    const isMap = v !== null && typeof v === 'object' && !Array.isArray(v)
    if (props.kind === 'list' && !Array.isArray(v)) { error.value = t('settings.json.expectedList'); return }
    if (props.kind === 'dict' && !isMap) { error.value = t('settings.json.expectedMap'); return }
    error.value = null
    emit('update:modelValue', v)
  } catch (e) { error.value = t('settings.json.invalid', { error: readableError(e) }) }
}
</script>

<template>
  <div>
    <textarea :rows="Math.min(10, Math.max(2, text.split('\n').length))" spellcheck="false" :value="text" :aria-label="ariaLabel ?? undefined"
              :placeholder="kind === 'list' ? '[ … ]' : '{ … }'" @input="onInput(valueOf($event))"></textarea>
    <div v-if="error" class="ev-error">{{ error }}</div>
  </div>
</template>
