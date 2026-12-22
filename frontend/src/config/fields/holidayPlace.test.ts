import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref, resolveComponent } from 'vue'
import { registerFieldComponents } from './index'
import { i18n } from '../../i18n'
import { chooseCountry, chooseRegion, countryItems, type HolidayPlaces } from '../../lib/holidayPlace'

// Neutral example data, as GET /api/calendar/holiday-places sends it.
const PLACES: HolidayPlaces = {
  locale: 'en',
  countries: [
    { code: 'FR', name: 'France', regions: [] },
    { code: 'DE', name: 'Germany', regions: [{ code: 'BW', name: 'Baden-Württemberg' }, { code: 'BY', name: 'Bavaria' }] },
    { code: 'LU', name: 'Luxembourg', regions: [] },
  ],
}
const preview = vi.fn(async (country: string, region?: string) => ({
  country, region, region_code: region === 'ZH' ? null : region ?? null,
  country_name: { DE: 'Germany', LU: 'Luxembourg' }[country] ?? null,
  region_name: region === 'BY' ? 'Bavaria' : null,
  problem: region === 'ZH' ? "'ZH' is not a region of Germany: only its national holidays apply" : null,
  holidays: [{ date: '2026-12-25', name: 'Christmas Day' }, { date: '2027-01-01', name: "New Year's Day" }],
}))
vi.mock('../../api', () => ({
  fetchHolidayPlaces: async () => PLACES,
  fetchHolidayPreview: (c: string, r?: string) => preview(c, r),
}))

const flush = async () => { for (let i = 0; i < 4; i++) await nextTick(); await new Promise(r => setTimeout(r, 0)) }

const PERSON_SPECS = {
  id: { kind: 'str', label: 'Id' },
  holiday_country: { kind: 'str', label: 'Public holidays of', widget: 'holiday_place' },
  holiday_region: { kind: 'str', label: 'Region', widget: 'part_of:holiday_country', when: { holiday_country: '*' } },
}

/** A person's form (SchemaForm) holding *person*; `value()` is what it emits. */
async function mount(person: Record<string, unknown>) {
  const value = ref<Record<string, unknown> | undefined>(person)
  const Host = defineComponent({
    // SchemaForm is registered globally by registerFieldComponents.
    render: () => h(resolveComponent('SchemaForm'), {
      specs: PERSON_SPECS, modelValue: value.value,
      'onUpdate:modelValue': (v: Record<string, unknown> | undefined) => { value.value = v },
    }),
  })
  const el = document.createElement('div')
  document.body.appendChild(el)
  const app = createApp(Host)
  app.use(i18n)
  registerFieldComponents(app)
  app.mount(el)
  await flush()
  return { el, value: () => value.value }
}

const input = (el: Element) => el.querySelector('[data-testid="holiday-place"] input') as HTMLInputElement
const regionSelect = (el: Element) => el.querySelector('select[aria-label="Region"]') as HTMLSelectElement | null
async function pickCountry(el: Element, name: string) {
  input(el).dispatchEvent(new Event('focus'))
  input(el).value = name
  input(el).dispatchEvent(new Event('input'))
  await flush()
  const item = [...el.querySelectorAll('[role="option"]')].find(o => o.querySelector('.cfg-combo-label')?.textContent === name)!
  item.dispatchEvent(new MouseEvent('mousedown'))
  await flush()
}

afterEach(() => { vi.clearAllMocks(); document.body.innerHTML = '' })

describe('choosing public holidays by name', () => {
  it('lists "no public holidays" first, then the countries by name with the code as hint', () => {
    expect(countryItems(PLACES).map(i => i.label)).toEqual(['No public holidays', 'France', 'Germany', 'Luxembourg'])
    expect(countryItems(PLACES)[2]).toMatchObject({ value: 'DE', meta: 'DE' })
    expect(countryItems(null)).toEqual([{ value: '', label: 'No public holidays' }])
  })

  it('clears a region of another country, keeps one of the new country, and none removes both', () => {
    expect(chooseCountry(PLACES, { holiday_country: 'DE', holiday_region: 'BY' }, 'LU'))
      .toEqual({ holiday_country: 'LU', holiday_region: undefined })
    expect(chooseCountry(PLACES, { holiday_country: 'XX', holiday_region: 'BY' }, 'DE'))
      .toEqual({ holiday_country: 'DE', holiday_region: 'BY' })
    expect(chooseCountry(PLACES, { holiday_country: 'DE', holiday_region: 'BY' }, ''))
      .toEqual({ holiday_country: undefined, holiday_region: undefined })
    expect(chooseRegion({ holiday_country: 'DE' }, '')).toEqual({ holiday_country: 'DE', holiday_region: undefined })
  })

  it('shows the names of a stored country and region, and the coming holidays', async () => {
    const { el } = await mount({ id: 'alex', holiday_country: 'DE', holiday_region: 'BY' })
    expect(input(el).value).toBe('Germany')
    const select = regionSelect(el)!
    expect(select.selectedOptions[0].textContent).toBe('Bavaria')
    expect([...select.options].map(o => o.textContent)).toEqual(['National holidays only', 'Baden-Württemberg', 'Bavaria'])
    // The region is edited here, not as a field of its own.
    expect([...el.querySelectorAll('.cfg-name')].map(n => n.textContent?.trim())).toEqual(['Id', 'Public holidays of'])
    const next = el.querySelector('[data-testid="holiday-preview"]')!.textContent!
    expect(next).toContain('Next public holidays in Germany, Bavaria')
    expect(next).toContain('Christmas Day')
  })

  it('stores the code of a country picked by name, without a foreign region', async () => {
    const { el, value } = await mount({ id: 'alex', holiday_country: 'DE', holiday_region: 'BY' })
    await pickCountry(el, 'Luxembourg')
    expect(value()).toEqual({ id: 'alex', holiday_country: 'LU' })
    expect(regionSelect(el)).toBeNull()                 // no regions: no region field
    expect(input(el).value).toBe('Luxembourg')
    expect(preview).toHaveBeenLastCalledWith('LU', undefined)
  })

  it('"no public holidays" removes both keys and says so', async () => {
    const { el, value } = await mount({ id: 'alex', holiday_country: 'DE', holiday_region: 'BY' })
    await pickCountry(el, 'No public holidays')
    expect(value()).toEqual({ id: 'alex' })
    expect(el.querySelector('[data-testid="holiday-preview"]')!.textContent).toContain('No public holidays')
  })

  it('a region is picked from the list and stored as its code; national only leaves it out', async () => {
    const { el, value } = await mount({ id: 'alex', holiday_country: 'DE' })
    const select = regionSelect(el)!
    select.value = 'BW'
    select.dispatchEvent(new Event('change'))
    await flush()
    expect(value()).toEqual({ id: 'alex', holiday_country: 'DE', holiday_region: 'BW' })
    regionSelect(el)!.value = ''
    regionSelect(el)!.dispatchEvent(new Event('change'))
    await flush()
    expect(value()).toEqual({ id: 'alex', holiday_country: 'DE' })
  })

  it('reports a stored region the country does not have', async () => {
    const { el } = await mount({ id: 'alex', holiday_country: 'DE', holiday_region: 'ZH' })
    expect(el.querySelector('[data-testid="holiday-problem"]')!.textContent).toContain("'ZH' is not a region of Germany")
    expect([...regionSelect(el)!.options].map(o => o.textContent)).not.toContain('ZH')
  })
})
