<script setup lang="ts">
import type { ParamSpec } from '../../api'
import type { Cell, Run } from './tou'
import { computed } from 'vue'
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
import { buildWeek, runs, weekProblems, formatQuarter, DAY_NAMES } from './tou'
import { currencySymbol } from '../../lib/money'
=======
import { t } from '../../i18n'
import { buildWeek, runs, weekProblems, formatQuarter, dayName } from './tou'
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe

// The periods of a time-of-use tariff: a card per period (CardListEditor)
// and below them the resulting week, one bar per weekday coloured by period,
// with the gaps and overlaps spelled out.
const props = withDefaults(defineProps<{
  spec: ParamSpec
  modelValue?: unknown
  selfId?: string
}>(), { modelValue: undefined, selfId: '' })
defineEmits<{ 'update:modelValue': [value: unknown] }>()

const periods = computed<({ price_per_kwh?: unknown } | null | undefined)[]>(
  () => (Array.isArray(props.modelValue) ? props.modelValue : []))
const week = computed(() => buildWeek(periods.value))
const problems = computed(() => weekProblems(week.value))
const days = computed(() => week.value.table.map((day, d) => ({
  name: dayName(d),
  runs: runs(day).map(r => ({ ...r, left: (r.start / 96) * 100, width: ((r.end - r.start) / 96) * 100 })),
})))
const priceOf = (i: number) => {
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
  const p = periods.value[i]?.price_per_kwh
  return typeof p === 'number' ? `${p} ${currencySymbol()}/kWh` : 'no price'
=======
  const p = periods.value[i]?.price_eur_per_kwh
  return typeof p === 'number' ? `${p} €/kWh` : t('settings.tou.noPrice')
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
}
// Categorical slots in fixed order (see styles: --tou-1 … --tou-8); a 9th
// period and beyond repeat nothing: they are shown in neutral grey.
const colorClass = (cell: Cell) => (cell === null ? 'is-gap' : cell === -1 ? 'is-overlap'
  : cell < 8 ? `tou-${cell + 1}` : 'tou-other')
const label = (day: { name: string }, r: Run<Cell>) => {
  const range = t('settings.tou.range', { day: day.name, from: formatQuarter(r.start), to: formatQuarter(r.end) })
  if (r.cell === null) return t('settings.tou.segmentNoPrice', { range })
  if (r.cell === -1) return t('settings.tou.segmentOverlap', { range })
  return t('settings.tou.segment', { range, name: week.value.names[r.cell], price: priceOf(r.cell) })
}
</script>

<template>
  <div class="cfg-tou">
    <CardListEditor :spec="spec" :model-value="modelValue" :self-id="selfId" @update:model-value="$emit('update:modelValue', $event)" />
    <figure v-if="periods.length" class="cfg-tou-week" :aria-label="$t('settings.tou.week')">
      <figcaption class="cfg-name">{{ $t('settings.tou.week') }}</figcaption>
      <div class="cfg-tou-grid">
        <span></span>
        <div class="cfg-tou-ticks" aria-hidden="true"><span v-for="h in [0, 6, 12, 18, 24]" :key="h" :style="{ left: (h / 24 * 100) + '%' }">{{ String(h).padStart(2, '0') }}</span></div>
        <template v-for="day in days" :key="day.name">
          <span class="cfg-tou-day">{{ day.name }}</span>
          <div class="cfg-tou-bar">
            <span v-for="r in day.runs" :key="r.start" :class="['cfg-tou-seg', colorClass(r.cell)]"
                  :style="{ left: r.left + '%', width: r.width + '%' }" :title="label(day, r)" :aria-label="label(day, r)" role="img"></span>
          </div>
        </template>
      </div>
      <ul class="cfg-tou-legend">
        <li v-for="(name, i) in week.names" :key="i"><span :class="['cfg-tou-swatch', colorClass(i)]"></span>{{ name }} <span class="cfg-hint">{{ week.defaults.includes(i) ? $t('settings.tou.allOtherTimes', { price: priceOf(i) }) : priceOf(i) }}</span></li>
        <li v-if="problems.length"><span class="cfg-tou-swatch is-gap"></span>{{ $t('settings.tou.noPrice') }} / <span class="cfg-tou-swatch is-overlap"></span>{{ $t('settings.tou.overlapLegend') }}</li>
      </ul>
      <ul v-if="problems.length" class="cfg-tou-problems" role="status">
        <li v-for="p in problems" :key="p">⚠ {{ p }}</li>
      </ul>
      <div v-else class="cfg-hint">{{ $t('settings.tou.complete') }}</div>
    </figure>
  </div>
</template>
