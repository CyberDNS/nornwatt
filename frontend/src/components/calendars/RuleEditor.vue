<script setup lang="ts">
// One rule: how the title is matched, the calendar, the day type and the car,
// with the recent and upcoming events it would match, read live before saving.
import { onUnmounted, ref, watch } from 'vue'
import type { CalendarRulePreview } from '../../api'
import { previewCalendarRule, readableError } from '../../api'
import type { CalendarRule } from '../../lib/calendarRules'
import { MAX_PATTERN_LENGTH, cleanRule, ruleKinds, ruleProblem } from '../../lib/calendarRules'
import type { CalendarSetup } from '../../composables/useCalendarSetup'
import { dayKey, fmt, fmtDayDateYear } from '../../lib/format'
import { localDay } from '../../lib/plotTime'
import { backendText } from '../../i18n/backend'

const props = defineProps<{ setup: CalendarSetup, rule: CalendarRule }>()
const emit = defineEmits<{ done: [CalendarRule | null] }>()
const s = props.setup

const edit = ref<CalendarRule>({ match: 'equals', title: '', calendar: '', car: '', ...props.rule })
const preview = ref<CalendarRulePreview | null>(null)
const loading = ref(false)
const problem = ref<string | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined
let seq = 0

async function refresh() {
  problem.value = ruleProblem(edit.value)
  if (problem.value) { preview.value = null; return }
  const mine = ++seq
  loading.value = true
  try {
    const res = await previewCalendarRule(cleanRule(edit.value), [...s.selected.value])
    if (mine !== seq) return
    preview.value = res
    problem.value = res.problem && backendText(res.problem)
  } catch (e) {
    if (mine === seq) problem.value = readableError(e)
  } finally {
    if (mine === seq) loading.value = false
  }
}
watch(edit, () => { clearTimeout(timer); timer = setTimeout(refresh, 400) }, { deep: true, immediate: true })
onUnmounted(() => clearTimeout(timer))

const fmtDay = (d: string) => fmtDayDateYear(localDay(d))
const today = dayKey(new Date())
</script>

<template>
  <div class="re" data-testid="rule-editor">
    <div class="re-grid">
      <label>
        <span>{{ $t('calendars.rule.match') }}</span>
        <select v-model="edit.match" data-testid="rule-kind">
          <option v-for="k in ruleKinds()" :key="k.kind" :value="k.kind">{{ k.label }}</option>
        </select>
      </label>
      <label v-if="edit.match !== 'calendar'">
        <span>{{ edit.match === 'regex' ? $t('calendars.rule.regex') : $t('calendars.rule.title') }}</span>
        <input v-model="edit.title" type="text" :maxlength="edit.match === 'regex' ? MAX_PATTERN_LENGTH : 500"
               data-testid="rule-title" :placeholder="edit.match === 'regex' ? $t('calendars.rule.regexPlaceholder') : ''">
      </label>
      <label>
        <span>{{ $t('calendars.rule.calendar') }}</span>
        <select v-model="edit.calendar" data-testid="rule-calendar">
          <option v-if="edit.match !== 'calendar'" value="">{{ $t('calendars.rule.everyCalendar') }}</option>
          <option v-for="e in [...s.selected.value]" :key="e" :value="e">{{ s.names.value[e] ?? e }}</option>
        </select>
      </label>
      <label>
        <span>{{ $t('calendars.rule.dayType') }}</span>
        <select v-model="edit.day_type" data-testid="rule-day-type">
          <option v-for="t in s.dayTypes.value" :key="t.type" :value="t.type">{{ t.label }}</option>
        </select>
      </label>
      <label>
        <span>{{ $t('calendars.rule.car') }}</span>
        <select v-model="edit.car" data-testid="rule-car">
          <option value="">{{ $t('calendars.rule.personsCars') }}</option>
          <option v-for="c in s.cars.value" :key="c.id" :value="c.id">{{ c.label }}</option>
        </select>
      </label>
    </div>

    <div class="re-preview" data-testid="rule-preview">
      <p v-if="problem" class="ev-error" data-testid="rule-problem">{{ problem }}</p>
      <template v-else-if="preview">
        <p class="re-count">
          {{ loading ? $t('calendars.rule.reading') : preview.matches.length
            ? $t('calendars.rule.matches', { n: fmt(preview.matches.length) }, preview.matches.length)
            : $t('calendars.rule.matchesNone') }}
          <span v-if="preview.from && preview.to" class="re-span">{{ $t('calendars.rule.span', { from: fmtDay(preview.from), to: fmtDay(preview.to) }) }}</span>
        </p>
        <p v-for="(msg, e) in preview.errors" :key="e" class="ev-error">{{ s.names.value[e] ?? e }}: {{ backendText(msg) }}</p>
        <ul class="re-list">
          <li v-for="m in preview.matches.slice(0, 30)" :key="m.calendar + m.date + m.title" :class="{ 're-future': m.date >= today }">
            <span class="re-date">{{ fmtDay(m.date) }}<template v-if="m.end !== m.date"> – {{ fmtDay(m.end) }}</template></span>
            <span class="re-title">{{ m.title }}</span>
            <span class="re-cal">{{ s.names.value[m.calendar] ?? m.calendar }}</span>
          </li>
        </ul>
        <p v-if="preview.matches.length > 30" class="panel-hint">{{ $t('calendars.rule.more', { n: fmt(preview.matches.length - 30) }) }}</p>
      </template>
      <p v-else-if="loading" class="re-count">{{ $t('calendars.rule.reading') }}</p>
    </div>

    <div class="re-actions">
      <button type="button" class="btn btn-primary" :disabled="!!problem" data-testid="rule-done"
              @click="emit('done', cleanRule(edit))">{{ $t('calendars.rule.use') }}</button>
      <button type="button" class="btn btn-neutral" @click="emit('done', null)">{{ $t('calendars.rule.cancel') }}</button>
    </div>
  </div>
</template>

<style scoped>
.re { border:1px solid var(--border); border-radius:10px; padding:12px; background:var(--card); }
.re-grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(12rem, 1fr)); gap:8px 12px; }
.re-grid label { display:grid; gap:3px; font-size:.78rem; color:var(--muted-foreground); }
.re-grid input, .re-grid select { font-size:.9rem; color:var(--foreground); }
.re-preview { margin-top:10px; }
.re-count { font-weight:600; font-size:.86rem; margin:0 0 4px; }
.re-span { font-weight:400; color:var(--muted-foreground); font-size:.78rem; margin-left:6px; }
.re-list { list-style:none; padding:0; margin:0; max-height:14rem; overflow:auto; font-size:.82rem; }
.re-list li { display:grid; grid-template-columns: 13rem 1fr auto; gap:8px; padding:3px 0; border-top:1px solid var(--border); color:var(--muted-foreground); }
.re-list li.re-future { color:var(--foreground); }
.re-title { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.re-cal { font-size:.74rem; }
.re-actions { display:flex; gap:6px; margin-top:10px; }
</style>
