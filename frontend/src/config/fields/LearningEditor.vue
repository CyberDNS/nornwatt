<script setup lang="ts">
import type { Specs } from '../../api'
import { computed, ref } from 'vue'
import { useConfig } from '../useConfig'
import { valueOf } from './dom'

// A device's `learning:` — on (the default), off, or on with options.  The
// options depend on what is learned: a consumption forecast (`consumer`) or a
// thermal model (`thermal_load`).
const props = withDefaults(defineProps<{
  /** 'consumer' | 'thermal_load' | '' */
  kind?: string
  /** true | false | { options } | undefined */
  modelValue?: unknown
}>(), { kind: '', modelValue: undefined })
const emit = defineEmits<{ 'update:modelValue': [value: unknown] }>()

const cfg = useConfig()
const specs = computed(() => (cfg.schema.value?.learning[props.kind] ?? null) as Specs | null)
const isOptions = computed(() => props.modelValue != null && typeof props.modelValue === 'object')
// "on, with options" stays open while no option is filled in yet (that is
// still plain "on" in the file).
const open = ref(false)
const mode = computed(() => (props.modelValue === false ? 'off' : (isOptions.value || open.value) ? 'options' : 'on'))
function setMode(m: string) {
  open.value = m === 'options'
  emit('update:modelValue', m === 'off' ? false : (m === 'options' && isOptions.value) ? props.modelValue : undefined)
}
const setOptions = (o: unknown) => emit('update:modelValue', o)
</script>

<template>
  <div class="cfg-plugin">
    <div class="cfg-grid">
      <div class="cfg-field">
        <select :value="mode" :aria-label="$t('settings.device.learning.label')" @change="setMode(valueOf($event))">
          <option value="on">{{ $t('settings.learning.on') }}</option>
          <option v-if="specs" value="options">{{ $t('settings.learning.options') }}</option>
          <option value="off">{{ $t('settings.learning.off') }}</option>
        </select>
      </div>
    </div>
    <SchemaForm v-if="mode === 'options' && specs" :specs="specs" :model-value="modelValue === true ? undefined : modelValue" extras @update:model-value="setOptions" />
  </div>
</template>
