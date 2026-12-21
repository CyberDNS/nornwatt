<script setup lang="ts">
// A value of a driving habit, marked when the habit took it from a wider
// level because it had none of its own (core/driving_habits `origin`).
import { computed } from 'vue'

const props = defineProps<{
  text: string
  /** The level it came from: 'type', 'weekday', 'kind'; empty: its own. */
  from?: string | null
  /** ISO weekday of the habit (0: a day type over all its weekdays). */
  weekday?: number
}>()

const LEVELS: Record<string, string> = {
  type: 'the same day type over all weekdays',
  weekday: 'the weekday model (all days of this weekday)',
}

const source = computed(() => {
  if (!props.from) return ''
  if (props.from === 'kind') {
    if (props.weekday && props.weekday >= 6) return 'all weekend days'
    if (props.weekday) return 'all days Monday to Friday'
    return 'all days of its kind (Monday to Friday, or the weekend)'
  }
  return LEVELS[props.from] ?? props.from
})
const title = computed(() => (source.value
  ? `Borrowed from ${source.value}: too few of these days showed it`
  : undefined))
</script>

<template>
  <span v-if="!from">{{ text }}</span>
  <span v-else :title="title" data-testid="borrowed">{{ text }}<sup class="borrowed-mark">↑</sup></span>
</template>

<style scoped>
.borrowed-mark { color: var(--muted-foreground); margin-left: 1px; cursor: help; }
</style>
