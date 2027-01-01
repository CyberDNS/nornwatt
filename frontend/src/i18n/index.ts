// The texts of the UI.  Every text the frontend writes itself comes from the
// catalogue (locales/<language>/*.json), keyed by a stable id grouped by area
// (nav.*, home.*, devices.*, …).  Templates use $t('id', { … }); scripts and
// helper modules import t from here.  A sentence is one message with named
// parameters, numbers, dates and units go in already formatted (lib/format),
// and counts choose their plural form by the browser's plural rules
// (i18n/plural).  Text the backend writes passes through i18n/backend.
//
// English is built in; another language is a catalogue of its own that is
// loaded when it is chosen, so the bundle does not grow with each language.
// The pseudo-language (i18n/pseudo) is switched on with ?pseudo=1 on the
// page URL (?pseudo=0 switches it off again; it is remembered).  A missing id
// warns in the console and shows as ⟬id⟭ in development and with the
// pseudo-language on.
import { createI18n } from 'vue-i18n'
import type { Messages } from './pseudo'
import en from './locales/en'
import { pluralRule } from './plural'
import { pseudoMessages } from './pseudo'

export const SOURCE_LANGUAGE = 'en'
/** The pseudo-language's id (the conventional pseudo-locale of English). */
export const PSEUDO_LANGUAGE = 'en-XA'
const PSEUDO_KEY = 'nornwatt.pseudo'

/** The other languages: one catalogue each, loaded on demand. */
const catalogues = import.meta.glob<Messages>(['./locales/*/index.ts', '!./locales/en/index.ts'], { import: 'default' })

/** The languages the UI can be shown in. */
export const LANGUAGES = [SOURCE_LANGUAGE, ...Object.keys(catalogues).map(p => p.split('/')[2])]

/** Whether the pseudo-language is asked for (?pseudo=1, remembered). */
export function pseudoRequested(search = globalThis.location?.search ?? '', storage: Storage | null = globalThis.localStorage ?? null): boolean {
  const asked = new URLSearchParams(search).get('pseudo')
  try {
    if (asked != null) {
      const on = ['1', 'true', 'yes', 'on'].includes(asked.toLowerCase())
      if (on) storage?.setItem(PSEUDO_KEY, '1')
      else storage?.removeItem(PSEUDO_KEY)
      return on
    }
    return storage?.getItem(PSEUDO_KEY) === '1'
  } catch {
    return false
  }
}

const pseudo = pseudoRequested()
const showMissing = import.meta.env.DEV || pseudo

/** What a missing id shows: ⟬id⟭ in development, the id itself otherwise. */
export function missingText(key: string): string {
  return showMissing ? `⟬${key}⟭` : key
}

const messages: Record<string, Messages> = { [SOURCE_LANGUAGE]: en }
if (pseudo) messages[PSEUDO_LANGUAGE] = pseudoMessages(en)

export const i18n = createI18n({
  legacy: false,
  globalInjection: true,
  locale: pseudo ? PSEUDO_LANGUAGE : SOURCE_LANGUAGE,
  fallbackLocale: SOURCE_LANGUAGE,
  messages,
  pluralRules: Object.fromEntries([...LANGUAGES, PSEUDO_LANGUAGE].map(l => [l, pluralRule(l)])),
  missingWarn: false,
  fallbackWarn: false,
  missing: (_locale, key) => {
    if (showMissing) console.warn(`[i18n] no text for "${key}" in the catalogue`)
    return missingText(key)
  },
})

/** Translates *key* (see vue-i18n's t): t('home.title'), t('x', { name }),
 *  t('x', { n: fmt(count) }, count) for a plural. */
export const t = i18n.global.t
/** Stands for the open value while a phrase is translated: a character of
 *  Unicode's private use area, in no text of the catalogue. */
const HOLE = '\uE000'

/** A text with one value left open (*hole*), translated once and then filled
 *  in per use: a chart's label for each of its points
 *  (phrase('savings.timeline.savedHover', 'amount')(fmtMoney(v))).  A
 *  translation per point costs a switch of the chart's range seconds.  For a
 *  text that does not change with the value's number (no plural of it). */
export function phrase(key: string, hole: string, params: Record<string, unknown> = {}): (value: string) => string {
  const parts = t(key, { ...params, [hole]: HOLE }).split(HOLE)
  return parts.length === 1 ? () => parts[0] : value => parts.join(value)
}
/** Whether the catalogue has a text for *key*. */
export const te = (key: string): boolean => i18n.global.te(key, SOURCE_LANGUAGE)

/** Switches the UI to *language*, loading its catalogue first. */
export async function setLanguage(language: string): Promise<void> {
  const g = i18n.global
  if (language !== SOURCE_LANGUAGE && language !== PSEUDO_LANGUAGE && !g.availableLocales.includes(language)) {
    const load = catalogues[`./locales/${language}/index.ts`]
    if (!load) return
    g.setLocaleMessage(language, await load())
  }
  if (language === PSEUDO_LANGUAGE && !g.availableLocales.includes(language)) {
    g.setLocaleMessage(language, pseudoMessages(en))
  }
  g.locale.value = language
}
