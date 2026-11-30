<script>
import { defineComponent, computed, onMounted, ref } from 'vue'
import { fetchNotifyTargets } from '../../api.js'

// Where Home Assistant sends a notification: one of its notification
// services (notify.mobile_app_…, for the companion app) or notify entities.
// Free text stays possible, e.g. while Home Assistant cannot be reached.
let cache = null

export default defineComponent({
  name: 'NotifyTargetPicker',
  props: {
    modelValue: { default: undefined },
    ariaLabel:  { type: String, default: null },
  },
  emits: ['update:modelValue'],
  setup(props) {
    const targets = ref(cache ?? [])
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
    return { items, unknown }
  },
})
</script>

<template>
  <span class="cfg-entity">
    <Combobox :model-value="modelValue" :items="items" placeholder="Search notification services …"
              :aria-label="ariaLabel" empty-text="No matching notification service"
              @update:model-value="$emit('update:modelValue', $event)" />
    <span v-if="unknown" class="cfg-entity-name warn">not found in Home Assistant</span>
  </span>
</template>
