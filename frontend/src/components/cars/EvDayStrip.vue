<script lang="ts">
import { fmt, fmtHhmm, fmtWeekday } from '../../lib/format'
import { localDay } from '../../lib/plotTime'

/** A day as the strip names it: "Sa 5". */
export function dayLabel(date: string): string {
  const d = localDay(date)
  return `${fmtWeekday(d).slice(0, 2)} ${fmt(Number(date.slice(8, 10)))}`
}
</script>

<script setup lang="ts">
import type { EvDay } from '../../api'

// A car's next days as a strip of chips: each day's target and time, its day
// type, and whether it was changed for that day.  A click picks the day (the
// card opens its editor).
defineProps<{
  days: EvDay[]
  /** The date of the day being edited. */
  editing?: string | null
  disabled?: boolean
}>()
defineEmits<{ pick: [day: EvDay] }>()

const DAY_TYPE_FROM: Record<string, string> = {
  manual: 'entered by hand', holiday: 'public holiday', default: 'working weekday', household: 'household',
  people: 'from its people',
}
// The car has day types (people or calendar entries): its targets per day type apply.
const dayTypeTitle = (d: EvDay) => (d.day_type
  ? `${d.day_type.label} (${DAY_TYPE_FROM[d.day_type.source ?? ''] ?? d.day_type.source}${d.day_type.detail ? ': ' + d.day_type.detail : ''})`
  : null)

// The strip's tooltip: the day type, and what sets the target.
const SOURCE_TITLES: Record<string, string> = {
  journey: 'Target of the journey', override: 'Changed for this day', day_type: 'Target of the day type', weekly: 'Weekly plan',
}
const dayTitle = (d: EvDay) => [dayTypeTitle(d), d.away ? 'The car is away' : null,
  SOURCE_TITLES[d.source] ?? null].filter(Boolean).join(' · ') || undefined
</script>

<template>
  <div class="ev-days">
    <button v-for="(day, i) in days" :key="day.date"
      :class="['ev-day-chip', 'src-' + day.source,
               { 'is-passed': day.passed, 'is-editing': editing === day.date,
                 'is-weekend': day.weekday >= 6, 'is-today': i === 0,
                 'is-journey': !!day.journey, 'is-away': day.away }]"
      :disabled="disabled" :title="dayTitle(day)"
      @click="$emit('pick', day)">
      <span class="ev-day-name">{{ dayLabel(day.date) }}</span>
      <template v-if="day.source === 'skip'">
        <span class="ev-day-soc ev-day-skip">skip</span>
        <span class="ev-day-time">&nbsp;</span>
      </template>
      <template v-else-if="day.target_soc_pct != null">
        <span class="ev-day-soc">{{ fmt(day.target_soc_pct) }}%</span>
        <span class="ev-day-time">{{ fmtHhmm(day.target_by) }}</span>
      </template>
      <template v-else>
        <span class="ev-day-soc ev-day-none">—</span>
        <span class="ev-day-time">&nbsp;</span>
      </template>
      <span v-if="day.away && day.day_type?.type !== 'away'" class="ev-day-type dt-away"
        data-testid="ev-day-type">Away</span>
      <span v-else-if="day.day_type" :class="['ev-day-type', 'dt-' + day.day_type.type]"
        data-testid="ev-day-type">{{ day.day_type.label }}</span>
      <span v-if="day.journey && !day.journey.complete" class="ev-day-dot ev-day-dot-warn"
        title="Journey without a distance"></span>
      <span v-if="day.source === 'override' || day.source === 'skip'" class="ev-day-dot"
        title="Modified for this day"></span>
    </button>
  </div>
</template>
