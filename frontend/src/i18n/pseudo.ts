// The pseudo-language: English with every letter accented, bracketed and a
// little longer.  It shows at a glance which text on a page comes from the
// catalogue (⟦Ŝàvíñĝš~~⟧) and which does not: text the frontend writes
// itself without the catalogue stays plain, and so does text from the
// backend and data (device names, numbers).  Switched on in development and
// for the browser tests; see i18n/index.ts.

export const PSEUDO_OPEN = '⟦'
export const PSEUDO_CLOSE = '⟧'

const ACCENTED: Record<string, string> = Object.fromEntries(
  [...'abcdeghiklnorstuwyzABCDEGHIKLNORSTUWYZ'].map((c, i) => [c, [...'àƀçðéĝĥíķĺñóŕšţúŵýžÀƁÇÐÉĜĤÍĶĹÑÓŔŠŢÚŴÝŽ'][i]]),
)

function accent(text: string): string {
  return [...text].map(c => ACCENTED[c] ?? c).join('')
}

/** Splits a message at the "|" between its plural forms (not inside "{…}"). */
function forms(message: string): string[] {
  const out: string[] = []
  let depth = 0
  let start = 0
  for (let i = 0; i < message.length; i++) {
    const c = message[i]
    if (c === '{') depth++
    else if (c === '}') depth = Math.max(0, depth - 1)
    else if (c === '|' && depth === 0) {
      out.push(message.slice(start, i))
      start = i + 1
    }
  }
  out.push(message.slice(start))
  return out
}

/** One form: the text accented, the placeholders ({name}, {'@'}) as they are. */
function pseudoForm(form: string): string {
  const lead = /^\s*/.exec(form)![0]
  const trail = /\s*$/.exec(form)![0]
  const body = form.slice(lead.length, form.length - trail.length)
  let out = ''
  let letters = 0
  let depth = 0
  for (const c of body) {
    if (c === '{') depth++
    if (depth > 0) out += c
    else {
      if (/\p{L}/u.test(c)) letters++
      out += accent(c)
    }
    if (c === '}') depth = Math.max(0, depth - 1)
  }
  const pad = '~'.repeat(Math.ceil(letters * 0.3))
  return `${lead}${PSEUDO_OPEN}${out}${pad}${PSEUDO_CLOSE}${trail}`
}

/** A message of the catalogue in the pseudo-language. */
export function pseudoMessage(message: string): string {
  return forms(message).map(pseudoForm).join('|')
}

export type Messages = { [key: string]: string | Messages }

/** A whole catalogue in the pseudo-language. */
export function pseudoMessages(messages: Messages): Messages {
  return Object.fromEntries(Object.entries(messages).map(([k, v]) => [k, typeof v === 'string' ? pseudoMessage(v) : pseudoMessages(v)]))
}
