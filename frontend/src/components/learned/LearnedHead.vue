<script setup lang="ts">
// The head of a learned model: whether planning uses it, when it was
// fitted, and the button to fit it again now.
import { computed, ref } from 'vue'
import { readableError, refitLearned } from '../../api'
import { backendText } from '../../i18n/backend'
import { fmtDateTime } from '../../lib/format'
import { learnedStatus } from '../../lib/learned'
import type { LearnedItem } from '../../lib/learned/types'

const props = defineProps<{ item: LearnedItem }>()
const emit = defineEmits<{ refresh: [] }>()

const error = ref('')
const busy = ref(false)

async function refit() {
  if (busy.value) return
  busy.value = true
  try {
    await refitLearned(props.item.id)
    error.value = ''
    emit('refresh')
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = false
  }
}

const fittedAt = computed(() => {
  const model = 'model' in props.item ? props.item.model : null
  const at = model?.fitted_at ?? props.item.fitted_at
  return at ? fmtDateTime(at) : '—'
})
const statusPill = computed(() => learnedStatus(props.item))
</script>

<template>
  <div class="learn-head">
    <span :class="['pill', statusPill.cls]">{{ statusPill.text }}</span>
    <span class="learn-spacer"></span>
    <span class="stamp">{{ $t('learning.head.fitted', { at: fittedAt }) }}</span>
    <button class="btn btn-neutral" :disabled="busy" @click="refit">
      {{ busy ? $t('learning.head.refitting') : $t('learning.head.refit') }}
    </button>
  </div>

  <div v-if="error || item.last_error" class="ev-error" style="margin-bottom:8px">
    ⚠ {{ error || backendText(item.last_error) }}
  </div>
</template>
