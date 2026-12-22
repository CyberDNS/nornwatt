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
import { t } from '../../i18n'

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

const DAY_TYPE_FROM: Record<string, () => string> = {
  manual: () => t('calendars.source.manual'), holiday: () => t('calendars.source.holiday'),
  default: () => t('calendars.source.default'), household: () => t('calendars.source.household'),
  people: () => t('calendars.source.people'),
}
// The car has day types (people or calendar entries): its targets per day type apply.
function dayTypeTitle(d: EvDay): string | null {
  if (!d.day_type) return null
  const label = d.day_type.label
  const from = DAY_TYPE_FROM[d.day_type.source ?? '']?.() ?? d.day_type.source
  return d.day_type.detail
    ? t('cars.days.typeTitleDetail', { label, from, detail: d.day_type.detail })
    : t('cars.days.typeTitle', { label, from })
}

// The strip's tooltip: the day type, and what sets the target.
const SOURCE_TITLES: Record<string, () => string> = {
  journey: () => t('cars.days.sourceJourney'), override: () => t('cars.days.sourceOverride'),
  day_type: () => t('cars.days.sourceDayType'), weekly: () => t('cars.days.sourceWeekly'),
}
const dayTitle = (d: EvDay) => [dayTypeTitle(d), d.away ? t('cars.days.away') : null,
  SOURCE_TITLES[d.source]?.() ?? null].filter(Boolean).join(' · ') || undefined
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
        <span class="ev-day-soc ev-day-skip">{{ $t('cars.days.skip') }}</span>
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
        data-testid="ev-day-type">{{ $t('cars.days.awayChip') }}</span>
      <span v-else-if="day.day_type" :class="['ev-day-type', 'dt-' + day.day_type.type]"
        data-testid="ev-day-type">{{ day.day_type.label }}</span>
      <span v-if="day.journey && !day.journey.complete" class="ev-day-dot ev-day-dot-warn"
        :title="$t('cars.days.noDistance')"></span>
      <span v-if="day.source === 'override' || day.source === 'skip'" class="ev-day-dot"
        :title="$t('cars.days.modified')"></span>
    </button>
  </div>
</template>
