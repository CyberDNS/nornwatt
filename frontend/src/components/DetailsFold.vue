<script setup lang="ts">
import { ChevronDown } from '@lucide/vue'
import { inject, provide, ref, useId } from 'vue'
import { detailsOpen, setDetailsOpen } from '../lib/detailsFold'

// The one way from the simple view to the details, on every page: a fold at
// the foot of the card it belongs to, closed by default, the same word
// everywhere.  This browser remembers whether it is open (not a setting);
// opening it never changes the card above it.  The contents are only made
// once it is opened.
const props = defineProps<{
  /** Names the fold in this browser's memory, e.g. "home.today". */
  id: string
  /** Open it now, without remembering it (a link that points into it). */
  reveal?: boolean
}>()
const open = ref(props.reveal || detailsOpen(props.id))
const bodyId = useId()
// Within an open fold everything is a detail already: a fold there shows its
// contents without a second "Details".
const nested = inject<boolean>('nornwatt.inDetails', false)
provide('nornwatt.inDetails', true)
function toggle() {
  open.value = !open.value
  setDetailsOpen(props.id, open.value)
}
</script>

<template>
  <slot v-if="nested" />
  <div v-else class="details-fold" :class="{ open }" :data-details="id">
    <button
      type="button" class="details-toggle" :aria-expanded="open" :aria-controls="bodyId"
      data-testid="details-toggle" @click="toggle"
    >
      <ChevronDown class="details-chevron" :size="15" aria-hidden="true" />
      {{ open ? $t('common.details.hide') : $t('common.details.show') }}
    </button>
    <div v-if="open" :id="bodyId" class="details-body" data-testid="details-body">
      <slot />
    </div>
  </div>
</template>
