<script setup lang="ts">
// The rules in their order: where several match the same person and day, the
// rule higher in the list wins.  Move, edit, remove, add.
import { ArrowDown, ArrowUp, Pencil, Trash2 } from '@lucide/vue'
import { computed, ref } from 'vue'
import type { CalendarRule } from '../../lib/calendarRules'
import { moved, ruleCondition } from '../../lib/calendarRules'
import RuleEditor from './RuleEditor.vue'
import type { CalendarSetup } from '../../composables/useCalendarSetup'

const props = defineProps<{ setup: CalendarSetup }>()
const s = props.setup
const editing = ref<number | 'new' | null>(null)

const shown = computed(() => s.draft.value.rules.map((rule, index) => ({ rule, index })))

function done(index: number | 'new', rule: CalendarRule | null) {
  editing.value = null
  if (!rule) return
  const rules = [...s.draft.value.rules]
  if (index === 'new') rules.push(rule)
  else rules[index] = rule
  s.setRules(rules)
}
const remove = (i: number) => s.setRules(s.draft.value.rules.filter((_, j) => j !== i))
const move = (i: number, step: number) => s.setRules(moved(s.draft.value.rules, i, step))
const newRule = (): CalendarRule => ({ match: 'contains', title: '', day_type: s.dayTypes.value[1]?.type ?? 'home_office', calendar: '' })
</script>

<template>
  <div class="rl" data-testid="rule-list">
    <p v-if="!shown.length" class="panel-hint">{{ $t('calendars.rules.none') }}</p>
    <ol class="rl-list">
      <li v-for="{ rule, index } in shown" :key="index" :data-testid="'rule-' + index">
        <RuleEditor v-if="editing === index" :setup="setup" :rule="rule"  @done="done(index, $event)" />
        <div v-else class="rl-row">
          <span class="rl-n">{{ index + 1 }}</span>
          <span class="rl-text">
            <span class="rl-cond">{{ ruleCondition(rule) }}</span>
            <span :class="['rl-type', 'dt-' + rule.day_type]">{{ s.dayTypeLabel(rule.day_type) }}</span>
            <span class="rl-meta">
              {{ rule.calendar ? (s.names.value[rule.calendar] ?? rule.calendar) : $t('calendars.rules.everyCalendar') }}<template v-if="rule.car"> · {{ s.carLabel(rule.car) }}</template>
            </span>
          </span>
          <span class="rl-btns">
            <button type="button" class="btn btn-neutral btn-icon" :disabled="index === 0" :aria-label="$t('calendars.rules.up')" @click="move(index, -1)"><ArrowUp /></button>
            <button type="button" class="btn btn-neutral btn-icon" :disabled="index === s.draft.value.rules.length - 1" :aria-label="$t('calendars.rules.down')" @click="move(index, 1)"><ArrowDown /></button>
            <button type="button" class="btn btn-neutral btn-icon" :aria-label="$t('calendars.rules.edit')" @click="editing = index"><Pencil /></button>
            <button type="button" class="btn btn-neutral btn-icon" :aria-label="$t('calendars.rules.remove')" @click="remove(index)"><Trash2 /></button>
          </span>
        </div>
      </li>
    </ol>
    <RuleEditor v-if="editing === 'new'" :setup="setup" :rule="newRule()" @done="done('new', $event)" />
    <button v-else type="button" class="btn btn-neutral" data-testid="add-rule" @click="editing = 'new'">{{ $t('calendars.rules.add') }}</button>
    <p v-if="shown.length > 1" class="panel-hint rl-hint">
      {{ $t('calendars.rules.order') }}
    </p>
  </div>
</template>

<style scoped>
.rl-list { list-style:none; padding:0; margin:0 0 8px; display:grid; gap:6px; }
.rl-row { display:flex; align-items:center; gap:10px; padding:6px 8px; border:1px solid var(--border); border-radius:8px; }
.rl-n { width:1.6rem; height:1.6rem; border-radius:50%; background:var(--muted); display:grid; place-items:center; font-size:.78rem; font-weight:600; flex:none; }
.rl-text { flex:1; display:flex; flex-wrap:wrap; align-items:center; gap:4px 8px; font-size:.88rem; min-width:0; }
.rl-type { padding:1px 8px; border-radius:999px; font-size:.78rem; }
.rl-meta { flex-basis:100%; font-size:.74rem; color:var(--muted-foreground); }
.rl-btns { display:flex; gap:2px; flex:none; }
.rl-btns :deep(svg) { width:14px; height:14px; }
.rl-hint { margin-top:6px; }
.dt-working_away { background:color-mix(in oklab, #64748b 18%, transparent); }
.dt-home_office { background:color-mix(in oklab, #2563eb 18%, transparent); }
.dt-day_off { background:color-mix(in oklab, #16a34a 18%, transparent); }
.dt-public_holiday { background:color-mix(in oklab, #dc2626 18%, transparent); }
.dt-away { background:color-mix(in oklab, #d97706 20%, transparent); }
.dt-journey { background:color-mix(in oklab, #9333ea 18%, transparent); }
</style>
