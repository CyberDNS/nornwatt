<script setup lang="ts">
// A car's charge target per day type (core/day_types.DayTypeTarget): the
// weekly plan of the day, no deadline, or a target of its own.  A day
// override still comes first; the template comes before the weekly plan.
import { onMounted, ref } from 'vue'
import type { EvDayTypeTarget } from '../../api'
import { fetchEvPlan, readableError, saveEvDayTypeTargets } from '../../api'
import NumberInput from '../NumberInput.vue'
import { t } from '../../i18n'

const props = defineProps<{ vehicleId: string }>()
const emit = defineEmits<{ saved: [] }>()

const modes = () => [
  { mode: 'weekly', label: t('cars.dayTypes.modeWeekly') },
  { mode: 'none', label: t('cars.dayTypes.modeNone') },
  { mode: 'target', label: t('cars.dayTypes.modeTarget') },
]

/** A row of the form: every type has a target to edit, used when its mode is 'target'. */
type Row = EvDayTypeTarget & { target_soc_pct: number, target_by: string }

const rows = ref<Row[]>([])
const dirty = ref(false)
const busy = ref(false)
const error = ref('')

async function load() {
  try {
    const plan = await fetchEvPlan(props.vehicleId)
    rows.value = (plan.day_type_targets ?? []).map(d => ({
      ...d, target_soc_pct: d.target_soc_pct ?? 80, target_by: d.target_by ?? '07:00',
    }))
    dirty.value = false
  } catch (e) {
    error.value = readableError(e)
  }
}
onMounted(load)

async function save() {
  busy.value = true
  error.value = ''
  try {
    await saveEvDayTypeTargets(props.vehicleId, rows.value.map(r => ({
      day_type: r.day_type, mode: r.mode,
      ...(r.mode === 'target' ? { target_soc_pct: Number(r.target_soc_pct), target_by: r.target_by } : {}),
    })))
    dirty.value = false
    emit('saved')
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="dt-targets" data-testid="day-type-targets">
    <p class="panel-hint" style="margin:0 0 8px">
      {{ $t('cars.dayTypes.hint') }}
    </p>
    <div class="dt-grid">
      <div v-for="row in rows" :key="row.day_type" class="dt-row" :data-testid="'dt-' + row.day_type">
        <span class="dt-name">{{ row.label }}</span>
        <select v-model="row.mode" :disabled="busy" :aria-label="$t('cars.dayTypes.targetLabel', { label: row.label })" @change="dirty = true">
          <option v-for="m in modes()" :key="m.mode" :value="m.mode">{{ m.label }}</option>
        </select>
        <template v-if="row.mode === 'target'">
          <NumberInput v-model="row.target_soc_pct" :decimals="0"
                 :disabled="busy" :aria-label="$t('cars.dayTypes.socLabel', { label: row.label })" @input="dirty = true" />
          <span class="dt-pct">%</span>
          <input v-model="row.target_by" type="time" :disabled="busy" :aria-label="$t('cars.dayTypes.byLabel', { label: row.label })"
                 @input="dirty = true">
        </template>
      </div>
    </div>
    <div class="dt-actions">
      <button class="btn btn-primary" :disabled="busy || !dirty" @click="save">{{ $t('cars.dayTypes.save') }}</button>
    </div>
    <p v-if="error" class="ev-error">{{ error }}</p>
  </div>
</template>

<style scoped>
.dt-grid { display:grid; gap:6px; }
.dt-row { display:grid; grid-template-columns: 8.5rem 9rem auto auto auto; gap:6px; align-items:center; }
.dt-name { font-size:.88rem; }
.dt-row input[type=number] { width:4.5rem; }
.dt-pct { font-size:.82rem; color:var(--muted-foreground); }
.dt-actions { margin-top:10px; }
</style>
