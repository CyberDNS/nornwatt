<script setup lang="ts">
import { Info } from '@lucide/vue'
import { onBeforeUnmount, onMounted, ref } from 'vue'

// An explanation behind an information icon: a click (or tap) opens it under
// the icon, another click, Escape or a click elsewhere closes it.  For text
// that explains a panel without being needed to read it.
withDefaults(defineProps<{ label?: string }>(), { label: 'Explanation' })
const open = ref(false)
const root = ref<HTMLElement | null>(null)
function outside(event: MouseEvent) {
  if (open.value && root.value && !root.value.contains(event.target as Node)) open.value = false
}
onMounted(() => document.addEventListener('click', outside))
onBeforeUnmount(() => document.removeEventListener('click', outside))
</script>

<template>
  <span ref="root" class="info-hint" @keydown.esc="open = false">
    <button type="button" class="info-hint-button" :aria-label="label" :aria-expanded="open" data-testid="info-hint"
            @click.stop="open = !open">
      <Info :size="15" />
    </button>
    <span v-if="open" class="info-hint-text" role="note"><slot /></span>
  </span>
</template>
