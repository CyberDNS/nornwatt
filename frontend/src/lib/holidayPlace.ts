// A person's public holidays by country and region name (Settings, People):
// the form shows names, config.yaml keeps the codes (holiday_country,
// holiday_region).  The places come from GET /api/calendar/holiday-places
// (core/public_holidays).
import { t } from '../i18n'

export interface Region { code: string, name: string }
export interface Country { code: string, name: string, regions: Region[] }
export interface HolidayPlaces { locale: string, countries: Country[] }
export interface Place { holiday_country?: string, holiday_region?: string }

/** The first entry of the country list: no public holidays at all. */
export const noHolidays = () => t('calendars.holidays.none')
/** The first entry of the region list: the country's national holidays. */
export const nationalOnly = () => t('calendars.holidays.nationalOnly')

export function countryOf(places: HolidayPlaces | null, code: string | undefined): Country | undefined {
  const c = code?.trim().toUpperCase()
  return c ? places?.countries.find(x => x.code === c) : undefined
}

/** The country list of the search field: "no public holidays" first, then the
 *  countries by name, each with its code as a hint (and searchable by it). */
export function countryItems(places: HolidayPlaces | null) {
  return [
    { value: '', label: noHolidays() },
    ...(places?.countries ?? []).map(c => ({ value: c.code, label: c.name, meta: c.code })),
  ]
}

/** The regions offered for *country* (none for a country without regions). */
export function regionsOf(places: HolidayPlaces | null, country: string | undefined): Region[] {
  return countryOf(places, country)?.regions ?? []
}

/** The place after choosing *country*: no country removes both keys; a region
 *  that is not one of the new country's is cleared. */
export function chooseCountry(places: HolidayPlaces | null, current: Place, country: string | undefined): Place {
  const code = country || undefined
  if (!code) return { holiday_country: undefined, holiday_region: undefined }
  const keep = !!current.holiday_region && code === current.holiday_country
    || regionsOf(places, code).some(r => r.code === current.holiday_region)
  return { holiday_country: code, holiday_region: keep ? current.holiday_region : undefined }
}

/** The place after choosing *region* ("" or undefined: the national holidays only). */
export function chooseRegion(current: Place, region: string | undefined): Place {
  return { holiday_country: current.holiday_country, holiday_region: region || undefined }
}
