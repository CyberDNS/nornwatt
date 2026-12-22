<script setup lang="ts">
import type { ConfigEntry } from '../api'
import type { Direction } from './useConfig'
import { computed, ref } from 'vue'
import EntryForm from './EntryForm.vue'
import { useConfig, tariffDirection } from './useConfig'
import { currencySymbol } from '../lib/money'

// A section whose entries are configured through plugins: list + form.
// Tariffs are listed in two sections, purchase and feed-in (`direction`),
// each with an add button for its kind.
const props = defineProps<{ name: 'tariffs' | 'forecasts' }>()
const emit = defineEmits<{ notice: [message: string | null] }>()

interface Group { direction: Direction | null, title: string | null, hint: string | undefined, entries: ConfigEntry[] }

const cfg = useConfig()
// The page only shows the panel once the schema and the file are there.
const collection = computed(() => cfg.schema.value!.collections.find(c => c.name === props.name)!)
const entries = computed(() => cfg.file.value?.[props.name] ?? [])
const isTariffs = computed(() => props.name === 'tariffs')
const groups = computed<Group[]>(() => (isTariffs.value
  ? (['import', 'export'] as const).map(d => ({
      direction: d,
      title: d === 'import' ? 'Purchase tariffs' : 'Feed-in tariffs',
      hint: d === 'import' ? 'What a kWh drawn from the grid costs.' : 'What a kWh fed into the grid pays.',
      entries: entries.value.filter(e => tariffDirection(e.settings) === d),
    }))
  : [{ direction: null, title: null, hint: collection.value.description, entries: entries.value }]))
/** The entry (null: a new one, starting from *initial*) while a form is open. */
const editing = ref<{ entry: ConfigEntry | null, initial: Record<string, unknown> | null } | null>(null)

const direction = (e: ConfigEntry) => tariffDirection(e.settings)
// Where the tariff is used: the site's purchase tariff, the grid connection's
// feed-in tariff, the meters and devices that name it, tariffs built on it.
function uses(e: ConfigEntry): string[] {
  const devices = cfg.file.value?.devices ?? []
  const key = direction(e) === 'export' ? 'export_tariff' : 'import_tariff'
  const named = devices.filter(d => d[key] === e.id)
  const out: string[] = []
  if (cfg.tariffOf(null, direction(e)) === e.id) {
    out.push(direction(e) === 'export' ? 'pays the feed-in' : 'default meter')
  }
  const meters = named.filter(d => d.category === 'meter').map(d => d.label || d.id)
  if (meters.length) out.push(`meter${meters.length > 1 ? 's' : ''} ${meters.join(', ')}`)
  const others = named.filter(d => d.category !== 'meter').length
  if (others) out.push(`${others} device${others === 1 ? '' : 's'} of their own`)
  const built = entries.value.filter(o => o.settings?.base === e.id).map(o => o.id)
  if (built.length) out.push(`base of ${built.join(', ')}`)
  return out
}
const unused = (e: ConfigEntry) => isTariffs.value && !uses(e).length

// A few telling settings for the list row.
function facts(e: ConfigEntry): string[] {
  const out: string[] = []
  const specs = cfg.plugins(collection.value.plugin_kind).find(p => p.type === e.type)?.settings
  for (const [k, v] of Object.entries(e.settings)) {
    if (v == null || typeof v === 'object' || k === 'direction') continue
    const label = specs?.[k]?.label ?? k
    out.push(`${label.replace(/ \(.*\)$/, '')}: ${v}`)
    if (out.length === 3) break
  }
  if (isTariffs.value) {
    // Power charges live under "More settings": name them in the row.
    const charges = (e.settings.power_charges ?? []) as ({ type?: string, threshold_kw?: number, price_per_kw_month?: number } | null)[]
    for (const pc of charges) {
      if (pc?.type === 'power_threshold') out.push(`Power charge above ${pc.threshold_kw} kW`)
      else if (pc?.type === 'monthly_peak') out.push(`Month peak ${pc.price_per_kw_month} ${currencySymbol()}/kW`)
    }
  }
  return out
}
function open(entry: ConfigEntry | null, initial: Record<string, unknown> | null = null) {
  emit('notice', null); editing.value = { entry, initial }; window.scrollTo({ top: 0 })
}
function addLabel(d: Direction | null) {
  if (!isTariffs.value) return `+ Add ${collection.value.plugin_kind}`
  return d === 'export' ? '+ Add feed-in tariff' : '+ Add purchase tariff'
}
function done(message: string) { editing.value = null; emit('notice', message) }
</script>

<template>
  <EntryForm v-if="editing" :key="editing.entry?.id ?? 'new'" :collection="collection" :entry="editing.entry"
             :initial="editing.initial" @done="done" @cancel="editing = null" />
  <template v-else>
    <template v-for="(g, i) in groups" :key="g.direction ?? 'all'">
      <h2 v-if="g.title" class="cfg-group-title" :style="i ? 'margin-top:18px' : ''">{{ g.title }}</h2>
      <div class="cfg-toolbar">
        <span class="cfg-hint">{{ g.hint }}</span>
        <span class="ev-actions-spacer"></span>
        <button class="btn btn-primary" :data-testid="'add-' + (g.direction ?? collection.plugin_kind)"
                @click="open(null, g.direction === 'export' ? { direction: 'export' } : null)">{{ addLabel(g.direction) }}</button>
      </div>
      <div class="panel full">
        <div class="cfg-list">
          <button v-for="e in g.entries" :key="e.id" type="button" class="cfg-row" @click="open(e)">
            <span class="cfg-row-main"><span class="dev-label">{{ e.id }}</span></span>
            <span class="cfg-row-meta">
              <span class="pill cfg-type">{{ cfg.pluginTitle(collection.plugin_kind, e.type ?? '') }}</span>
              <span v-for="f in facts(e)" :key="f" class="cfg-link">{{ f }}</span>
              <template v-if="isTariffs">
                <span v-for="u in uses(e)" :key="u" class="cfg-link">{{ u }}</span>
                <span v-if="unused(e)" class="pill pill-off" title="No meter or device names it">not used</span>
              </template>
            </span>
            <span class="cfg-row-edit">Edit ›</span>
          </button>
          <div v-if="!g.entries.length" class="cfg-hint" style="padding:8px 6px">Nothing configured yet.</div>
        </div>
      </div>
    </template>
  </template>
</template>
