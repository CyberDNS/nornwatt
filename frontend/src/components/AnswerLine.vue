<script setup lang="ts">
import type { Answer } from '../lib/answer'
import { CircleCheck, Clock } from '@lucide/vue'

// The answer of a page in a few words, at its top: whether everything is
// fine and what happens next (lib/answer).
defineProps<{ answer: Answer }>()
</script>

<template>
  <p class="answer-line" :class="`answer-${answer.tone}`" role="status" :aria-label="$t('common.answer.aria')" data-testid="answer-line">
    <CircleCheck v-if="answer.tone === 'ok'" class="answer-icon" :size="16" aria-hidden="true" />
    <Clock v-else class="answer-icon" :size="16" aria-hidden="true" />
    <span class="answer-text">
      <template v-for="(part, i) in answer.parts" :key="i">
        <span v-if="i" class="answer-sep" aria-hidden="true">·</span>
        <span :class="i === 0 && answer.tone === 'ok' && answer.parts.length > 1 ? 'answer-lead' : ''">{{ part }}</span>
      </template>
    </span>
  </p>
</template>
