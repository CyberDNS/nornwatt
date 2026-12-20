<script setup lang="ts">
// The calendars of Home Assistant: select the ones Nornwatt reads, and whose
// days each describes (a person, or the household for a shared calendar).
import type { CalendarSetup } from './useCalendarSetup'

/* eslint-disable @typescript-eslint/no-explicit-any */
const props = defineProps<{ setup: CalendarSetup }>()
const s = props.setup

const ownerOf = (entity: string) => {
  const src = s.draft.value.sources.find(x => x.entity === entity)
  return src?.owner || 'household'
}
const fmt = (iso: string | null | undefined) => iso ? new Date(iso).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' }) : ''
</script>

<template>
  <div class="cp-list" data-testid="calendar-picker">
    <p v-if="!s.calendars.value.length" class="panel-hint">
      Home Assistant has no calendar entities{{ s.info.value?.connected === false ? ', or is not connected' : '' }}.
      Any calendar integration works (CalDAV, Google, Microsoft 365, a local calendar, …).
    </p>
    <div v-for="c in s.calendars.value" :key="c.entity" class="cp-row" :data-testid="'cal-src-' + c.entity">
      <label class="cp-check">
        <input type="checkbox" :checked="s.selected.value.has(c.entity)"
               @change="s.toggle(c.entity, ($event.target as HTMLInputElement).checked)">
        <span>
          <b>{{ c.name }}</b>
          <span class="cp-entity">{{ c.entity }}</span>
        </span>
      </label>
      <label v-if="s.selected.value.has(c.entity)" class="cp-owner">
        <span>Days of</span>
        <select :value="ownerOf(c.entity)" :aria-label="'Owner of ' + c.name"
                @change="s.setOwner(c.entity, ($event.target as HTMLSelectElement).value)">
          <option v-for="o in s.owners.value" :key="o.owner" :value="o.id">{{ o.label }}</option>
        </select>
      </label>
      <span v-if="c.status?.error" class="cp-status cp-bad" :title="c.status.error">Cannot be read: {{ c.status.error }}</span>
      <span v-else-if="c.status?.last_ok" class="cp-status">Read {{ fmt(c.status.last_ok) }}</span>
      <span v-else-if="c.selected && !c.in_home_assistant" class="cp-status cp-bad">Not in Home Assistant</span>
    </div>
  </div>
</template>

<style scoped>
.cp-list { display:grid; gap:6px; }
.cp-row { display:flex; flex-wrap:wrap; align-items:center; gap:8px 16px; padding:8px 10px; border:1px solid var(--border); border-radius:8px; }
.cp-check { display:flex; align-items:center; gap:8px; flex:1 1 16rem; cursor:pointer; }
.cp-entity { display:block; font-size:.74rem; color:var(--muted-foreground); }
.cp-owner { display:flex; align-items:center; gap:6px; font-size:.85rem; }
.cp-status { font-size:.76rem; color:var(--muted-foreground); }
.cp-bad { color:var(--destructive, #b91c1c); }
</style>
