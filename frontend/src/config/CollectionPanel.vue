<script setup lang="ts">
import type { ConfigEntry } from '../api'
import type { Direction } from './useConfig'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { t } from '../i18n'
import { backendText } from '../i18n/backend'
import EntryForm from './EntryForm.vue'
import type { Notice } from './notice'
import { fmt } from '../lib/format'
import { useConfig, tariffDirection } from './useConfig'
import { currencySymbol } from '../lib/money'

// A section whose entries are configured through plugins: list + form.
// Tariffs are listed in two sections, purchase and feed-in (`direction`),
// each with an add button for its kind.
const props = defineProps<{ name: 'tariffs' | 'forecasts' }>()
const emit = defineEmits<{ notice: [message: Notice | null] }>()

interface Group { direction: Direction | null, title: string | null, hint: string | undefined, entries: ConfigEntry[] }

const cfg = useConfig()
// The page only shows the panel once the schema and the file are there.
const collection = computed(() => cfg.schema.value!.collections.find(c => c.name === props.name)!)
const entries = computed(() => cfg.file.value?.[props.name] ?? [])
const isTariffs = computed(() => props.name === 'tariffs')
const groups = computed<Group[]>(() => (isTariffs.value
  ? (['import', 'export'] as const).map(d => ({
      direction: d,
      title: d === 'import' ? t('settings.tariffs.purchaseTitle') : t('settings.tariffs.feedInTitle'),
      hint: d === 'import' ? t('settings.tariffs.purchaseHint') : t('settings.tariffs.feedInHint'),
      entries: entries.value.filter(e => tariffDirection(e.settings) === d),
    }))
  : [{ direction: null, title: null, hint: backendText(collection.value.description), entries: entries.value }]))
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
    out.push(direction(e) === 'export' ? t('settings.tariffs.use.paysFeedIn') : t('settings.tariffs.use.defaultMeter'))
  }
  const meters = named.filter(d => d.category === 'meter').map(d => d.label || d.id)
  if (meters.length) out.push(t('settings.tariffs.use.meters', { names: meters.join(', ') }, meters.length))
  const others = named.filter(d => d.category !== 'meter').length
  if (others) out.push(t('settings.tariffs.use.devices', { n: fmt(others) }, others))
  const built = entries.value.filter(o => o.settings?.base === e.id).map(o => o.id)
  if (built.length) out.push(t('settings.tariffs.use.baseOf', { names: built.join(', ') }))
  return out
}
const unused = (e: ConfigEntry) => isTariffs.value && !uses(e).length

// A few telling settings for the list row.
function facts(e: ConfigEntry): string[] {
  const out: string[] = []
  const specs = cfg.plugins(collection.value.plugin_kind).find(p => p.type === e.type)?.settings
  for (const [k, v] of Object.entries(e.settings)) {
    if (v == null || typeof v === 'object' || k === 'direction') continue
    const label = specs?.[k]?.label ? backendText(specs[k].label) : k
    out.push(t('settings.collection.fact', { label: label.replace(/ \(.*\)$/, ''), value: String(v) }))
    if (out.length === 3) break
  }
  if (isTariffs.value) {
    // Power charges live under "More settings": name them in the row.
    const charges = (e.settings.power_charges ?? []) as ({ type?: string, threshold_kw?: number, price_per_kw_month?: number } | null)[]
    for (const pc of charges) {
      if (pc?.type === 'power_threshold') out.push(t('settings.tariffs.powerThreshold', { kw: String(pc.threshold_kw) }))
      else if (pc?.type === 'monthly_peak') out.push(t('settings.tariffs.monthlyPeak', { price: String(pc.price_per_kw_month), currency: currencySymbol() }))
    }
  }
  return out
}
function open(entry: ConfigEntry | null, initial: Record<string, unknown> | null = null) {
  emit('notice', null); editing.value = { entry, initial }; window.scrollTo({ top: 0 })
}
function addLabel(d: Direction | null) {
  if (!isTariffs.value) return t('settings.collection.addForecast')
  return d === 'export' ? t('settings.tariffs.addFeedIn') : t('settings.tariffs.addPurchase')
}
function done(message: Notice) { editing.value = null; emit('notice', message) }

// A link from elsewhere (…/settings/tariffs?entry=<id>, e.g. from Online
// services) opens that entry's form once the configuration is loaded.
const route = useRoute()
const router = useRouter()
watch(() => [route.query.entry, entries.value.length] as const, ([id]) => {
  const entry = typeof id === 'string' ? entries.value.find(e => e.id === id) : undefined
  if (!entry) return
  open(entry)
  router.replace({ query: {} })
}, { immediate: true })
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
              <span class="pill cfg-type">{{ backendText(cfg.pluginTitle(collection.plugin_kind, e.type ?? '')) }}</span>
              <span v-for="f in facts(e)" :key="f" class="cfg-link">{{ f }}</span>
              <template v-if="isTariffs">
                <span v-for="u in uses(e)" :key="u" class="cfg-link">{{ u }}</span>
                <span v-if="unused(e)" class="pill pill-off" :title="$t('settings.tariffs.unusedHint')">{{ $t('settings.tariffs.unused') }}</span>
              </template>
            </span>
            <span class="cfg-row-edit">{{ $t('settings.actions.edit') }}</span>
          </button>
          <div v-if="!g.entries.length" class="cfg-hint" style="padding:8px 6px">{{ $t('settings.collection.empty') }}</div>
        </div>
      </div>
    </template>
  </template>
</template>
