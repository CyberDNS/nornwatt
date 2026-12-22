<script setup lang="ts">
// A value of a driving habit, marked when the habit took it from a wider
// level because it had none of its own (core/driving_habits `origin`).
import { computed } from 'vue'
import { t } from '../../i18n'

const props = defineProps<{
  text: string
  /** The level it came from: 'type', 'weekday', 'kind'; empty: its own. */
  from?: string | null
  /** ISO weekday of the habit (0: a day type over all its weekdays). */
  weekday?: number
}>()

const LEVELS = (): Record<string, string> => ({
  type: t('learning.borrowed.type'),
  weekday: t('learning.borrowed.weekday'),
})

const source = computed(() => {
  if (!props.from) return ''
  if (props.from === 'kind') {
    if (props.weekday && props.weekday >= 6) return t('learning.borrowed.weekend')
    if (props.weekday) return t('learning.borrowed.workdays')
    return t('learning.borrowed.kind')
  }
  return LEVELS()[props.from] ?? props.from
})
const title = computed(() => (source.value
  ? t('learning.borrowed.title', { source: source.value })
  : undefined))
</script>

<template>
  <span v-if="!from">{{ text }}</span>
  <span v-else :title="title" data-testid="borrowed">{{ text }}<sup class="borrowed-mark">↑</sup></span>
</template>

<style scoped>
.borrowed-mark { color: var(--muted-foreground); margin-left: 1px; cursor: help; }
</style>
