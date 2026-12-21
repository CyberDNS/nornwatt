<script lang="ts">
import type { NotifyTarget } from '../../api'

// Shared by every picker on the page: the list is read once.
let cache: NotifyTarget[] | null = null
</script>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { fetchNotifyTargets } from '../../api'

// Where Home Assistant sends a notification: one of its notification
// services (notify.mobile_app_…, for the companion app) or notify entities.
// Free text stays possible, e.g. while Home Assistant cannot be reached.
const props = withDefaults(defineProps<{
  modelValue?: unknown
  ariaLabel?: string | null
}>(), { modelValue: undefined, ariaLabel: null })
defineEmits<{ 'update:modelValue': [value: unknown] }>()

const targets = ref<NotifyTarget[]>(cache ?? [])
onMounted(async () => {
  try {
    targets.value = cache = await fetchNotifyTargets()
  } catch { /* the field works without suggestions */ }
})
const items = computed(() => targets.value.map(t => ({
  value: t.value,
  label: t.label,
  detail: t.value,
  meta: t.value.startsWith('notify.mobile_app_') ? 'companion app' : '',
})))
const unknown = computed(() => !!props.modelValue && targets.value.length > 0
  && !targets.value.some(t => t.value === props.modelValue))
</script>

<template>
  <span class="cfg-entity">
    <Combobox :model-value="modelValue" :items="items" placeholder="Search notification services …"
              :aria-label="ariaLabel" empty-text="No matching notification service"
              @update:model-value="$emit('update:modelValue', $event)" />
    <span v-if="unknown" class="cfg-entity-name warn">not found in Home Assistant</span>
  </span>
</template>
