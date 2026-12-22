<script setup lang="ts">
// Settings → Calendars: the Home Assistant calendars Nornwatt reads into day
// types, and the rules (server/calendars.py, core/calendar_source).
// A guided flow: select calendars → what the frequent titles mean → the
// rules and their order.
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import CalendarPicker from '../components/calendars/CalendarPicker.vue'
import RuleList from '../components/calendars/RuleList.vue'
import TitleSuggestions from '../components/calendars/TitleSuggestions.vue'
import { useCalendarSetup } from '../composables/useCalendarSetup'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import { fmt } from '../lib/format'
import { type Notice, notice } from './notice'

const emit = defineEmits<{ notice: [Notice | null] }>()
const s = useCalendarSetup()
const step = ref(1)

onMounted(async () => {
  await s.load()
  if (s.selected.value.size) s.scan()
})

async function save() {
  if (await s.save()) emit('notice', notice(t('settings.calendars.saved'), t('settings.calendars.savedWaiting')))
}
async function next() {
  step.value++
  if (step.value === 2 && !s.suggestions.value.length) await s.scan()
}
const hasPeople = computed(() => s.owners.value.some(o => o.owner !== 'household'))
const STEPS = computed(() => [t('settings.calendars.step.select'), t('settings.calendars.step.titles'), t('settings.calendars.step.rules')])
</script>

<template>
  <div class="cals">
    <p class="panel-hint cals-intro">
      {{ $t('settings.calendars.intro') }}
      <RouterLink v-if="s.info.value && !hasPeople" class="section-link" to="/settings/people">{{ $t('settings.calendars.addPeople') }}</RouterLink>
    </p>
    <p v-if="s.error.value" class="ev-error">{{ backendText(s.error.value) }}</p>

    <!-- A guided flow: calendars → what the titles mean → rules and order -->
      <ol class="cals-steps" data-testid="calendar-steps">
        <li v-for="(t, i) in STEPS" :key="t" :class="{ on: step === i + 1, done: step > i + 1 }">
          <button type="button" :disabled="i > 0 && !s.selected.value.size" @click="step = i + 1; i === 1 && !s.suggestions.value.length && s.scan()">
            <span class="cals-n">{{ i + 1 }}</span>{{ t }}
          </button>
        </li>
      </ol>

      <section v-if="step === 1" class="panel full">
        <h3>{{ $t('settings.calendars.select.title') }}</h3>
        <p class="panel-hint">{{ $t('settings.calendars.select.hint') }}</p>
        <CalendarPicker :setup="s" />
        <div class="cals-nav"><button type="button" class="btn btn-primary" :disabled="!s.selected.value.size" @click="next">{{ $t('settings.calendars.select.next') }}</button></div>
      </section>

      <section v-if="step === 2" class="panel full">
        <h3>{{ $t('settings.calendars.titles.title') }}</h3>
        <p class="panel-hint">{{ $t('settings.calendars.titles.hint') }}</p>
        <TitleSuggestions :setup="s" />
        <div class="cals-nav">
          <button type="button" class="btn btn-neutral" @click="step = 1">{{ $t('settings.actions.back') }}</button>
          <button type="button" class="btn btn-primary" @click="next">{{ $t('settings.calendars.titles.next') }}</button>
        </div>
      </section>

      <section v-if="step === 3" class="panel full">
        <h3>{{ $t('settings.calendars.rules.title') }}</h3>
        <p class="panel-hint">{{ $t('settings.calendars.rules.hint') }}</p>
        <RuleList :setup="s" />
        <div class="cals-nav"><button type="button" class="btn btn-neutral" @click="step = 2">{{ $t('settings.actions.back') }}</button></div>
      </section>

    <!-- Save -->
    <div class="cals-save panel full" :class="{ dirty: s.dirty.value }">
      <template v-if="s.dirty.value">
        <span>{{ $t('settings.calendars.unsaved') }}</span>
        <button type="button" class="btn btn-primary" :disabled="s.busy.value" data-testid="save-calendars" @click="save">{{ $t('settings.actions.save') }}</button>
        <button type="button" class="btn btn-neutral" :disabled="s.busy.value" @click="s.reset()">{{ $t('settings.actions.discard') }}</button>
      </template>
      <template v-else-if="s.draft.value.sources.length">
        <span class="panel-hint">{{ $t('settings.calendars.readEvery', { n: fmt(s.draft.value.read_interval_min ?? 60) }) }}</span>
        <button type="button" class="btn btn-neutral" :disabled="s.reading.value" data-testid="read-calendars" @click="s.readNow()">
          {{ s.reading.value ? $t('settings.calendars.reading') : $t('settings.calendars.readNow') }}
        </button>
        <RouterLink class="section-link" to="/calendar">{{ $t('settings.calendars.calendarLink') }}</RouterLink>
      </template>
      <p v-for="e in s.errors.value" :key="e" class="ev-error">{{ backendText(e) }}</p>
    </div>
  </div>
</template>

<style scoped>
.cals { display:grid; gap:12px; }
.cals-intro { margin:0; }
.cals h3 { margin:0 0 4px; font-size:1rem; }
.cals-steps { list-style:none; padding:0; margin:0; display:flex; flex-wrap:wrap; gap:6px; }
.cals-steps button { display:flex; align-items:center; gap:6px; padding:6px 12px; border-radius:999px; border:1px solid var(--border); background:var(--card); font-size:.86rem; cursor:pointer; }
.cals-steps li.on button { border-color:var(--primary); color:var(--primary); font-weight:600; }
.cals-steps li.done .cals-n { background:var(--primary); color:var(--primary-foreground, #fff); }
.cals-n { width:1.4rem; height:1.4rem; border-radius:50%; background:var(--muted); display:grid; place-items:center; font-size:.74rem; }
.cals-nav { display:flex; gap:6px; margin-top:12px; justify-content:flex-end; }
.cals-save { position:sticky; bottom:8px; z-index:2; display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
.cals-save.dirty { border-color:var(--primary); }
</style>
