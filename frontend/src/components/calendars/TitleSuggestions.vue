<script setup lang="ts">
// The titles that occur often in the selected calendars, with their count:
// the user says what each means (a simple rule) or that it means nothing.
import { computed, ref } from 'vue'
import type { CalendarSuggestion } from '../../api'
import type { CalendarSetup } from '../../composables/useCalendarSetup'

const props = defineProps<{ setup: CalendarSetup }>()
const s = props.setup
const showIgnored = ref(false)

const rows = computed(() => s.suggestions.value
  .filter(x => showIgnored.value || s.suggestionChoice(x) !== '-' || !x.ignored)
  .slice(0, 40))
const hidden = computed(() => s.suggestions.value.filter(x => x.ignored).length)
const where = (x: CalendarSuggestion) => Object.keys(x.calendars).map(e => s.names.value[e] ?? e).join(', ')
function choose(x: CalendarSuggestion, value: string) {
  s.mapSuggestion(x, value === '' ? null : value)
}
</script>

<template>
  <div class="ts" data-testid="title-suggestions">
    <div class="ts-head">
      <button type="button" class="btn btn-neutral" :disabled="s.scanning.value || !s.selected.value.size"
              data-testid="scan-titles" @click="s.scan()">
        {{ s.scanning.value ? 'Reading the calendars…' : s.suggestions.value.length ? 'Read again' : 'Find frequent titles' }}
      </button>
      <label v-if="hidden" class="ts-toggle"><input v-model="showIgnored" type="checkbox"> Show the {{ hidden }} that mean nothing</label>
    </div>
    <p v-for="(msg, e) in s.scanErrors.value" :key="e" class="ev-error">{{ s.names.value[e] ?? e }}: {{ msg }}</p>
    <p v-if="!s.scanning.value && s.suggestions.value.length && !rows.length" class="panel-hint">No title occurs more than once.</p>
    <table v-if="rows.length" class="ts-table">
      <thead><tr><th>Title</th><th class="ts-n">Events</th><th>Means</th></tr></thead>
      <tbody>
        <tr v-for="x in rows" :key="x.key" :data-testid="'suggestion-' + x.key">
          <td>
            <span class="ts-title">{{ x.title }}</span>
            <span class="ts-where">{{ where(x) }}</span>
          </td>
          <td class="ts-n">{{ x.count }}</td>
          <td>
            <select :value="s.suggestionChoice(x)" :aria-label="'Meaning of ' + x.title"
                    :class="{ 'ts-set': s.suggestionChoice(x) && s.suggestionChoice(x) !== '-' }"
                    @change="choose(x, ($event.target as HTMLSelectElement).value)">
              <option value="">Not decided</option>
              <option v-for="t in s.dayTypes.value" :key="t.type" :value="t.type">{{ t.label }}</option>
              <option value="-">Means nothing</option>
            </select>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.ts-head { display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-bottom:8px; }
.ts-toggle { font-size:.82rem; color:var(--muted-foreground); display:flex; gap:4px; align-items:center; }
.ts-table { width:100%; border-collapse:collapse; font-size:.88rem; }
.ts-table th { text-align:left; font-weight:500; color:var(--muted-foreground); font-size:.76rem; padding:4px 6px; }
.ts-table td { padding:5px 6px; border-top:1px solid var(--border); vertical-align:middle; }
.ts-n { text-align:right; width:4rem; font-variant-numeric:tabular-nums; }
.ts-title { font-weight:500; }
.ts-where { display:block; font-size:.72rem; color:var(--muted-foreground); }
.ts-set { font-weight:600; }
</style>
