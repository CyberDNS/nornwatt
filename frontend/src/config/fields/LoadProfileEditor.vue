<script lang="ts">
import type { Specs } from '../../api'
import { t } from '../../i18n'

const DAY_TYPES = ['weekdays', 'weekends', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
const rowFields = (): Specs => ({
  hour: { kind: 'int', required: true, minimum: 0, maximum: 23, label: t('settings.profile.hour'), description: t('settings.profile.hourHint') },
  consumed_kwh: { kind: 'float', required: true, minimum: 0, label: t('settings.profile.kwh'), description: t('settings.profile.kwhHint') },
})

type Rows = { hour?: number, consumed_kwh?: number }[]
type Profile = Record<string, Rows>

// config.yaml accepts { weekdays: [...] } and the list form [{ weekdays: [...] }].
function normalize(raw: unknown): Profile {
  if (Array.isArray(raw)) {
    const out: Profile = {}
    for (const item of raw) {
      if (item && typeof item === 'object') for (const [k, v] of Object.entries(item)) if (Array.isArray(v)) out[k] = v
    }
    return out
  }
  return raw && typeof raw === 'object' ? raw as Profile : {}
}
</script>

<script setup lang="ts">
import { computed } from 'vue'
import { fmt } from '../../lib/format'

// A static load profile: per day type, the energy consumed in each part of
// the day.  One table per day type, with the day's total.
const props = withDefaults(defineProps<{ modelValue?: unknown }>(), { modelValue: undefined })
const emit = defineEmits<{ 'update:modelValue': [value: Profile | undefined] }>()

const profile = computed(() => normalize(props.modelValue))
const used = computed(() => Object.keys(profile.value))
const free = computed(() => DAY_TYPES.filter(d => !used.value.includes(d)))
const total = (rows: Rows | undefined) => (rows ?? []).reduce((sum, r) => sum + (Number(r?.consumed_kwh) || 0), 0)
function emitProfile(next: Profile) { emit('update:modelValue', Object.keys(next).length ? next : undefined) }
function setRows(day: string, rows: Rows | undefined) {
  emitProfile({ ...profile.value, [day]: rows ?? [] })
}
function removeDay(day: string) {
  const { [day]: _gone, ...rest } = profile.value
  emitProfile(rest)
}
function addDay(e: Event) {
  const select = e.target as HTMLSelectElement
  if (select.value) emitProfile({ ...profile.value, [select.value]: [{ hour: 0, consumed_kwh: 0 }] })
  select.value = ''
}
</script>

<template>
  <div class="cfg-profile">
    <div v-for="day in used" :key="day" class="cfg-profile-day">
      <div class="cfg-profile-head">
        <span class="cfg-profile-name">{{ day }}</span>
        <span class="cfg-hint">{{ $t('settings.profile.perDay', { kwh: fmt(total(profile[day]), 2) }) }}</span>
        <span class="ev-actions-spacer"></span>
        <button type="button" class="btn btn-danger cfg-mini" @click="removeDay(day)">{{ $t('settings.profile.removeDay', { day }) }}</button>
      </div>
      <TableEditor :fields="rowFields()" :model-value="profile[day]" :item-label="$t('settings.profile.segment')" @update:model-value="setRows(day, $event)" />
    </div>
    <select v-if="free.length" class="cfg-profile-add" :aria-label="$t('settings.profile.addLabel')" @change="addDay">
      <option value="">{{ $t('settings.profile.add') }}</option>
      <option v-for="d in free" :key="d" :value="d">{{ d }}</option>
    </select>
    <div class="cfg-hint">{{ $t('settings.profile.fallback') }}</div>
  </div>
</template>
