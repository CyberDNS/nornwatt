// Plural forms chosen by the browser's plural rules (Intl.PluralRules), so a
// language with more than two forms (Polish: one, few, many, other) can list
// all of them.  A plural message lists its forms separated by "|" in the
// order of CATEGORIES, leaving out the ones its language does not use:
// English "{n} device | {n} devices" is one | other.

/** The plural categories in the order a message lists them. */
export const CATEGORIES: Intl.LDMLPluralRule[] = ['zero', 'one', 'two', 'few', 'many', 'other']

/** The categories *locale* uses, in message order. */
export function categoriesOf(locale: string): Intl.LDMLPluralRule[] {
  const used = new Set(new Intl.PluralRules(locale).resolvedOptions().pluralCategories)
  return CATEGORIES.filter(c => used.has(c))
}

/** The rule vue-i18n calls for *locale*: the index of the form for *choice*
 *  among *choicesLength* forms.  A message with fewer forms than the language
 *  has falls back to its last one. */
export function pluralRule(locale: string): (choice: number, choicesLength: number) => number {
  const rules = new Intl.PluralRules(locale)
  const order = categoriesOf(locale)
  return (choice, choicesLength) => {
    const i = order.indexOf(rules.select(Math.abs(choice)))
    return Math.min(i < 0 ? order.length - 1 : i, choicesLength - 1)
  }
}
