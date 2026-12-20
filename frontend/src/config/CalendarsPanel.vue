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
import { useCalendarSetup } from '../components/calendars/useCalendarSetup'

const emit = defineEmits<{ notice: [string | null] }>()
const s = useCalendarSetup()
const step = ref(1)

onMounted(async () => {
  await s.load()
  if (s.selected.value.size) s.scan()
})

async function save() {
  if (await s.save()) emit('notice', 'Calendars saved and applied. They are read again now, back as far as they go.')
}
async function next() {
  step.value++
  if (step.value === 2 && !s.suggestions.value.length) await s.scan()
}
const hasPeople = computed(() => s.owners.value.some(o => o.owner !== 'household'))
const STEPS = ['Select calendars', 'What the titles mean', 'Rules and their order']
</script>

<template>
  <div class="cals">
    <p class="panel-hint cals-intro">
      Nornwatt reads the calendars you select in Home Assistant and turns their events into day types: a home office day,
      a day off, a journey. Calendars are only read, never changed. Events no rule matches are ignored, and of a matched
      event only its title, date and day type are kept.
      <RouterLink v-if="s.info.value && !hasPeople" class="section-link" to="/settings/people">Add people first ›</RouterLink>
    </p>
    <p v-if="s.error.value" class="ev-error">{{ s.error.value }}</p>

    <!-- A guided flow: calendars → what the titles mean → rules and order -->
      <ol class="cals-steps" data-testid="calendar-steps">
        <li v-for="(t, i) in STEPS" :key="t" :class="{ on: step === i + 1, done: step > i + 1 }">
          <button type="button" :disabled="i > 0 && !s.selected.value.size" @click="step = i + 1; i === 1 && !s.suggestions.value.length && s.scan()">
            <span class="cals-n">{{ i + 1 }}</span>{{ t }}
          </button>
        </li>
      </ol>

      <section v-if="step === 1" class="panel full">
        <h3>Which calendars describe your days?</h3>
        <p class="panel-hint">A work calendar with home office entries, a shared family calendar, one per person. Pick whose days each one describes.</p>
        <CalendarPicker :setup="s" />
        <div class="cals-nav"><button type="button" class="btn btn-primary" :disabled="!s.selected.value.size" @click="next">Next: the titles</button></div>
      </section>

      <section v-if="step === 2" class="panel full">
        <h3>What do these titles mean?</h3>
        <p class="panel-hint">The titles that occur more than once over the last year and the coming months, most frequent first. Pick a day type for those that say something about the day; the rest can stay undecided or be hidden.</p>
        <TitleSuggestions :setup="s" />
        <div class="cals-nav">
          <button type="button" class="btn btn-neutral" @click="step = 1">Back</button>
          <button type="button" class="btn btn-primary" @click="next">Next: rules and order</button>
        </div>
      </section>

      <section v-if="step === 3" class="panel full">
        <h3>Rules</h3>
        <p class="panel-hint">Each title you mapped is a rule. Add rules on part of a title, a regular expression, or a whole calendar ("every event here is leave"), and put them in order.</p>
        <RuleList :setup="s" />
        <div class="cals-nav"><button type="button" class="btn btn-neutral" @click="step = 2">Back</button></div>
      </section>

    <!-- Save -->
    <div class="cals-save panel full" :class="{ dirty: s.dirty.value }">
      <template v-if="s.dirty.value">
        <span>Unsaved changes.</span>
        <button type="button" class="btn btn-primary" :disabled="s.busy.value" data-testid="save-calendars" @click="save">Save</button>
        <button type="button" class="btn btn-neutral" :disabled="s.busy.value" @click="s.reset()">Discard</button>
      </template>
      <template v-else-if="s.draft.value.sources.length">
        <span class="panel-hint">Read every {{ s.draft.value.read_interval_min ?? 60 }} min and after every change.</span>
        <button type="button" class="btn btn-neutral" :disabled="s.reading.value" data-testid="read-calendars" @click="s.readNow()">
          {{ s.reading.value ? 'Reading…' : 'Read now' }}
        </button>
        <RouterLink class="section-link" to="/calendar">Calendar ›</RouterLink>
      </template>
      <p v-for="e in s.errors.value" :key="e" class="ev-error">{{ e }}</p>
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
