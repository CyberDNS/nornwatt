<script setup lang="ts" generic="T">
import { ChevronDown } from '@lucide/vue'
import { computed, ref, useId } from 'vue'

// A list of the plan's reasons, the same everywhere: the first *rows* rows,
// the rest behind "N more" that opens them in place (and "less" folds them
// again).  The list is the caller's: each item is drawn by the default slot.
const props = withDefaults(defineProps<{ items: T[], rows?: number }>(), { rows: 3 })
const open = ref(false)
const listId = useId()
const hidden = computed(() => Math.max(0, props.items.length - props.rows))
const shown = computed(() => (open.value || !hidden.value ? props.items : props.items.slice(0, props.rows)))
</script>

<template>
  <div class="reason-fold">
    <div :id="listId"><slot :items="shown" /></div>
    <button
      v-if="hidden" type="button" class="details-toggle reason-fold-toggle" :class="{ open }"
      :aria-expanded="open" :aria-controls="listId" data-testid="reasons-more" @click="open = !open"
    >
      <ChevronDown class="details-chevron" :size="15" aria-hidden="true" />
      {{ open ? $t('common.fold.less') : $t('common.fold.more', { n: hidden }, hidden) }}
    </button>
  </div>
</template>

<style scoped>
.reason-fold-toggle { margin-top: 2px; }
.reason-fold-toggle.open .details-chevron { transform: rotate(180deg); }
</style>
