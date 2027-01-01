import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { createI18n } from 'vue-i18n'
import { backendText } from './backend'
import { i18n, missingText, phrase, pseudoRequested, t } from './index'
import en from './locales/en'
import { categoriesOf, pluralRule } from './plural'
import { PSEUDO_CLOSE, PSEUDO_OPEN, pseudoMessage, pseudoMessages } from './pseudo'
import type { Messages } from './pseudo'

function translator(locale: string, message: string) {
  const i = createI18n({ legacy: false, locale, messages: { [locale]: { m: message } }, pluralRules: { [locale]: pluralRule(locale) } })
  return (n: number) => i.global.t('m', { n: String(n) }, n)
}

describe('plural forms', () => {
  it('follow the English rules: one for 1, other for 0, 2 and 5', () => {
    const tr = translator('en', '{n} device | {n} devices')
    expect([0, 1, 2, 5].map(tr)).toEqual(['0 devices', '1 device', '2 devices', '5 devices'])
  })

  it('give a language with more forms all of them (Polish: one, few, many)', () => {
    expect(categoriesOf('pl')).toEqual(['one', 'few', 'many', 'other'])
    const tr = translator('pl', '{n} urządzenie | {n} urządzenia | {n} urządzeń | {n} urządzenia')
    expect([0, 1, 2, 5, 22].map(tr)).toEqual(['0 urządzeń', '1 urządzenie', '2 urządzenia', '5 urządzeń', '22 urządzenia'])
  })

  it('fall back to the last form a message has', () => {
    expect(translator('pl', '{n} kWh')(5)).toBe('5 kWh')
  })

  it('apply to the app catalogue (a duration of 1 vs 2)', () => {
    expect(t('common.duration.minutes', { n: '1' }, 1)).toBe('1 min')
  })
})

describe('a missing id', () => {
  it('is visible in development, with a warning', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    expect(t('nowhere.in.the.catalogue')).toBe('⟬nowhere.in.the.catalogue⟭')
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('nowhere.in.the.catalogue'))
    warn.mockRestore()
    expect(missingText('x.y')).toBe('⟬x.y⟭')
  })
})

describe('the pseudo-language', () => {
  it('accents, brackets and lengthens a text', () => {
    const p = pseudoMessage('Savings')
    expect(p.startsWith(PSEUDO_OPEN) && p.endsWith(PSEUDO_CLOSE)).toBe(true)
    expect(p).toMatch(/^⟦Šàví\S*ñĝš~+⟧$/)
    expect(p.length).toBeGreaterThan('Savings'.length + 2)
  })

  it('leaves parameters, literals and the plural separator as they are', () => {
    expect(pseudoMessage('since {when}')).toMatch(/^⟦šíñçé \{when\}~+⟧$/)
    expect(pseudoMessage("mail {'@'} home")).toContain("{'@'}")
    const forms = pseudoMessage('{n} device | {n} devices').split('|')
    expect(forms).toHaveLength(2)
    expect(forms[1]).toContain('{n}')
  })

  it('renders through vue-i18n with the values untouched', () => {
    const i = createI18n({ legacy: false, locale: 'x', messages: { x: pseudoMessages({ m: 'since {when} | {n} devices' }) }, pluralRules: { x: pluralRule('en') } })
    expect(i.global.t('m', { when: 'Mon 14:00', n: '5' }, 5)).toMatch(/^⟦5 ðévíçéš~+⟧$/)
    const one = createI18n({ legacy: false, locale: 'x', messages: { x: pseudoMessages({ m: 'since {when}' }) } })
    expect(one.global.t('m', { when: 'Mon 14:00' })).toMatch(/^⟦šíñçé Mon 14:00~+⟧$/)
  })

  it('covers every message of the catalogue', () => {
    const count = (m: Messages): number => Object.values(m).reduce<number>((n, v) => n + (typeof v === 'string' ? 1 : count(v)), 0)
    const p = pseudoMessages(en)
    expect(count(p)).toBe(count(en))
  })

  it('leaves text from the backend alone', () => {
    expect(backendText('Grid meter is not responding.')).toBe('Grid meter is not responding.')
    expect(backendText(null)).toBe('')
  })

  it('is switched on with ?pseudo=1 and remembered until ?pseudo=0', () => {
    const store = new Map<string, string>()
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v), removeItem: (k: string) => store.delete(k) } as unknown as Storage
    expect(pseudoRequested('', storage)).toBe(false)
    expect(pseudoRequested('?pseudo=1', storage)).toBe(true)
    expect(pseudoRequested('', storage)).toBe(true)
    expect(pseudoRequested('?pseudo=0', storage)).toBe(false)
    expect(pseudoRequested('', storage)).toBe(false)
  })
})

describe('the English catalogue', () => {
  it('is the language the UI starts in', () => {
    expect(i18n.global.locale.value).toBe('en')
  })

  it('has every id the sources use', () => {
    const SRC = join(__dirname, '..')
    const files = (dir: string): string[] => readdirSync(dir, { withFileTypes: true }).flatMap(e => {
      const path = join(dir, e.name)
      if (e.isDirectory()) return files(path)
      return /\.(ts|vue)$/.test(e.name) && !/\.test\.ts$/.test(e.name) ? [path] : []
    })
    const has = (key: string) => key.split('.').reduce<unknown>((m, k) => (m as Messages | undefined)?.[k], en)
    const missing: string[] = []
    for (const path of files(SRC)) {
      const code = readFileSync(path, 'utf8').split('\n').filter(l => !/^\s*(\/\/|\*|\/\*)/.test(l)).join('\n')
      for (const m of code.matchAll(/(?<![\w.])\$?t\(\s*['"`]([\w.-]+)['"`]/g)) {
        if (typeof has(m[1]) !== 'string') missing.push(`${relative(SRC, path)}: ${m[1]}`)
      }
    }
    expect(missing).toEqual([])
  })
})

describe('a phrase', () => {
  it('is the translated text with its value filled in, as often as asked', () => {
    const saved = phrase('savings.timeline.savedHover', 'amount')
    expect(saved('+1.20 €')).toBe(t('savings.timeline.savedHover', { amount: '+1.20 €' }))
    expect(saved('−0.05 €')).toBe('Saved −0.05 €')
    expect(saved('')).toBe('Saved ')
    // The other values are given once; a text without the hole stays as it is.
    expect(phrase('savings.held.paidAhead', 'amount', { name: 'Car' })('1.00 €')).toBe('Car 1.00 € paid ahead')
    expect(phrase('savings.held.nothingOpen', 'amount', { name: 'Car' })('1.00 €')).toBe('Car nothing open')
  })
})
