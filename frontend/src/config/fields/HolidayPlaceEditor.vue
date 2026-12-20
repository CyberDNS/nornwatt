<script>
import { defineComponent, computed, inject, onMounted, ref, watch } from 'vue'
import { fetchHolidayPlaces, fetchHolidayPreview } from '../../api.js'
import { UI_LANGUAGE } from '../../lib/locale'
import { NATIONAL_ONLY, NO_HOLIDAYS, chooseCountry, chooseRegion, countryItems, regionsOf } from '../../lib/holidayPlace'
import { FORM_SCOPE } from './scope.js'

// A person's public holidays: the country by name (searchable, also by its
// code), the region from the country's own regions (only where it has any),
// and the next holidays that choice gives, before it is saved.  It edits
// holiday_country (its own field) and holiday_region (a `part_of:` field)
// together, through the form's scope; config.yaml keeps the codes.
let placesCache = null

export default defineComponent({
  name: 'HolidayPlaceEditor',
  props: {
    modelValue: { default: undefined },
    ariaLabel:  { type: String, default: null },
  },
  emits: ['update:modelValue'],
  setup(props, { emit }) {
    const scope = inject(FORM_SCOPE, null)
    const places = ref(placesCache)
    const loadError = ref('')
    onMounted(async () => {
      if (placesCache) return
      try {
        places.value = placesCache = await fetchHolidayPlaces(UI_LANGUAGE)
      } catch (e) {
        loadError.value = `The list of countries could not be loaded: ${e?.message ?? e}`
      }
    })
    const country = computed(() => props.modelValue || undefined)
    const region = computed(() => scope?.lookup('holiday_region') || undefined)
    const items = computed(() => countryItems(places.value))
    const regions = computed(() => regionsOf(places.value, country.value))
    const regionOptions = computed(() => regions.value.map(r => ({ value: r.code, label: r.name })))

    function update(place) {
      if (scope?.update) scope.update(place)
      else emit('update:modelValue', place.holiday_country)
    }
    const setCountry = (code) => update(chooseCountry(places.value, { holiday_country: country.value, holiday_region: region.value }, code))
    const setRegion = (code) => update(chooseRegion({ holiday_country: country.value }, code))

    // The next holidays of what the form holds now, and what is wrong with it.
    const preview = ref(null)
    let asked = 0
    async function load() {
      const n = ++asked
      if (!country.value) { preview.value = null; return }
      try {
        const answer = await fetchHolidayPreview(country.value, region.value, UI_LANGUAGE)
        if (n === asked) preview.value = answer
      } catch {
        if (n === asked) preview.value = null
      }
    }
    watch([country, region], load, { immediate: true })
    // A region the list knows under another spelling (a local alias) shows as its code.
    const regionValue = computed(() => preview.value?.region_code ?? region.value)
    const showRegion = computed(() => regions.value.length > 0 || !!region.value)
    const fmt = (d) => new Date(d + 'T00:00:00').toLocaleDateString(undefined,
      { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })
    return {
      items, regionOptions, country, region, regionValue, showRegion, preview, loadError,
      setCountry, setRegion, fmt, NO_HOLIDAYS, NATIONAL_ONLY,
    }
  },
})
</script>

<template>
  <div class="cfg-holiday" data-testid="holiday-place">
    <div class="cfg-holiday-pick">
      <Combobox class="cfg-holiday-country" :model-value="country ?? ''" :items="items" pick-only
                placeholder="Search a country …" :aria-label="ariaLabel || 'Public holidays of'"
                empty-text="No matching country" @update:model-value="setCountry" />
      <OptionSelect v-if="showRegion" class="cfg-holiday-region" :options="regionOptions" :model-value="regionValue"
                    :none="NATIONAL_ONLY" aria-label="Region" @update:model-value="setRegion" />
    </div>
    <p v-if="loadError" class="cfg-holiday-problem" role="alert">{{ loadError }}</p>
    <p v-if="preview?.problem" class="cfg-holiday-problem" role="alert" data-testid="holiday-problem">{{ preview.problem }}</p>
    <div class="cfg-holiday-next" data-testid="holiday-preview" aria-live="polite">
      <template v-if="!country">
        <span class="cfg-hint">{{ NO_HOLIDAYS }}: every working weekday stays a working day.</span>
      </template>
      <template v-else-if="preview && preview.holidays.length">
        <span class="cfg-hint">Next public holidays{{ preview.country_name ? ` in ${preview.country_name}` : '' }}{{ preview.region_name ? `, ${preview.region_name}` : '' }}:</span>
        <ul>
          <li v-for="h in preview.holidays" :key="h.date"><span class="cfg-holiday-date">{{ fmt(h.date) }}</span> {{ h.name }}</li>
        </ul>
      </template>
      <template v-else-if="preview">
        <span class="cfg-hint">No public holidays in the coming year.</span>
      </template>
    </div>
  </div>
</template>

<style scoped>
.cfg-holiday { display: flex; flex-direction: column; gap: 0.4rem; }
.cfg-holiday-pick { display: flex; flex-wrap: wrap; gap: 0.5rem; }
.cfg-holiday-pick > * { flex: 1 1 14rem; min-width: 0; }
.cfg-holiday-next ul { margin: 0.2rem 0 0; padding: 0; list-style: none; font-size: 0.875rem; }
.cfg-holiday-next li { padding: 0.05rem 0; }
.cfg-holiday-problem { margin: 0; color: var(--danger); font-size: 0.8rem; }
.cfg-holiday-date { display: inline-block; min-width: 9.5rem; color: var(--muted-foreground, #6b7280); font-variant-numeric: tabular-nums; }
</style>
