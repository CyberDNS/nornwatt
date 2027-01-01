<script setup lang="ts">
// The question on a new device's page when a device with stored data
// vanished from the configuration at the same time (its id was changed
// outside the UI): is it the same device?  Nothing moves without a "yes".
import { computed, ref } from 'vue'
import { answerIdChange, type IdQuestion } from '../api'
import { t } from '../i18n'

const props = defineProps<{ question: IdQuestion }>()
const emit = defineEmits<{ answered: [moved: boolean, oldId: string | null], later: [] }>()

const chosen = ref<string | null>(props.question.suggested)
const errors = ref<string[]>([])
const busy = ref(false)
// One clear match is named in the question; otherwise the user picks.
const pick = computed(() => props.question.suggested == null || props.question.candidates.length > 1)
const named = computed(() => props.question.candidates.find(c => c.id === chosen.value) ?? null)
// Only the id changed: the name alone would not tell them apart.
const oldName = computed(() => !named.value ? ''
  : named.value.label !== props.question.label ? named.value.label
    : t('settings.idQuestion.withId', { name: named.value.label, id: named.value.id }))

async function answer(kind: 'move' | 'new') {
  if (busy.value || (kind === 'move' && !chosen.value)) return
  busy.value = true
  errors.value = []
  try {
    const res = await answerIdChange(props.question.device_id, kind, kind === 'move' ? chosen.value : null)
    if (!res.ok) { errors.value = res.errors; return }
    emit('answered', kind === 'move', kind === 'move' ? chosen.value : null)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="panel cfg-idq" data-testid="id-question" :aria-labelledby="'idq-' + question.device_id">
    <h3 :id="'idq-' + question.device_id">{{ pick
      ? $t('settings.idQuestion.titlePick', { name: question.label })
      : $t('settings.idQuestion.title', { name: question.label, old: oldName }) }}</h3>
    <p class="cfg-note">{{ $t('settings.idQuestion.why') }}</p>
    <fieldset v-if="pick" class="cfg-idq-pick">
      <legend class="sr-only">{{ $t('settings.idQuestion.pickLegend') }}</legend>
      <label v-for="c in question.candidates" :key="c.id" class="cfg-idq-option">
        <input type="radio" :value="c.id" v-model="chosen" :name="'idq-pick-' + question.device_id" />
        <span>{{ c.label }} <code class="cfg-key">{{ c.id }}</code></span>
      </label>
    </fieldset>
    <div v-for="e in errors" :key="e" class="ev-error" role="alert">{{ e }}</div>
    <div class="cfg-idline">
      <button type="button" class="btn btn-primary" :disabled="busy || !chosen" @click="answer('move')">{{ $t('settings.idQuestion.move') }}</button>
      <button type="button" class="btn btn-neutral" :disabled="busy" @click="answer('new')">{{ $t('settings.idQuestion.new') }}</button>
      <button type="button" class="btn btn-neutral" :disabled="busy" @click="emit('later')">{{ $t('settings.idQuestion.later') }}</button>
    </div>
  </section>
</template>
