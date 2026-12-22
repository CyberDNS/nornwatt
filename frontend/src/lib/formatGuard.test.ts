// Numbers, dates, times and units are formatted in one place: lib/format,
// lib/plotTime and lib/regional (the formatting layer).  This test fails
// when a component, view or chart builder formats on its own again.
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = join(__dirname, '..')
// i18n/plural picks plural forms with Intl.PluralRules; it formats nothing.
const LAYER = new Set(['lib/format.ts', 'lib/plotTime.ts', 'lib/regional.ts', 'i18n/plural.ts'])

const RULES: [string, RegExp][] = [
  ['a fixed number of decimals (use fmt)', /\.toFixed\(/],
  ['the browser\'s locale (use lib/format)', /\.to(Locale(Date|Time)?|Date|Time)String\(/],
  ['the Intl API with a locale of its own (use lib/format)', /\bIntl\./],
  ['the browser\'s time zone (use lib/regional)', /\.(get|set)(Hours|Minutes|Seconds|Date|Day|Month|FullYear|TimezoneOffset)\(/],
  ['a date from local fields (use fromWall / dayStart)', /new Date\([^()]*,[^()]*\)/],
  ['a date-time without a zone, read in the browser\'s (use dayStart / fromWall)', /new Date\([`'"][^`'"]*T\d{2}:\d{2}(:\d{2}(\.\d+)?)?[`'"]\)/],
  ['a hand-written date or time pattern (use plotFormat / hoverX)', /%[-_0]?[aAbBdeHIjmMpSyY](?![a-z])/],
  ['a native number field (use NumberInput)', /type=["']number["']/],
]

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const path = join(dir, e.name)
    if (e.isDirectory()) return sources(path)
    return /\.(ts|vue)$/.test(e.name) && !/\.test\.ts$/.test(e.name) ? [path] : []
  })
}

describe('the formatting layer', () => {
  it('is the only place that formats numbers, dates, times and units', () => {
    const found: string[] = []
    for (const path of sources(SRC)) {
      const file = relative(SRC, path).replace(/\\/g, '/')
      if (LAYER.has(file)) continue
      readFileSync(path, 'utf8').split('\n').forEach((line, i) => {
        if (/^\s*(\/\/|\*|\/\*)/.test(line)) return   // comments may name what they avoid
        for (const [what, rule] of RULES) {
          if (rule.test(line)) found.push(`${file}:${i + 1}: ${what}: ${line.trim()}`)
        }
      })
    }
    expect(found).toEqual([])
  })

  it('catches what it is meant to', () => {
    const hits = (line: string) => RULES.filter(([, rule]) => rule.test(line)).map(([what]) => what)
    expect(hits('x.toFixed(2)')).toHaveLength(1)
    expect(hits("new Intl.DateTimeFormat('en-GB')")).toHaveLength(1)
    expect(hits('d.getHours()')).toHaveLength(1)
    expect(hits('new Date(y, m - 1, d)')).toHaveLength(1)
    expect(hits("tickformat: '%d.%m.'")).toHaveLength(1)
    expect(hits('<input type="number">')).toHaveLength(1)
    expect(hits('new Date(`${day.date}T00:00:00`)')).toHaveLength(1)
    expect(hits("new Date('2026-11-28T07:30')")).toHaveLength(1)
    // Plotly number formats (rendered with the layer's separators) and dates
    // from the layer are fine.
    expect(hits("hovertemplate: '%{y:.1f} kW · %{y:.0%}'")).toEqual([])
    expect(hits('new Date(Date.UTC(y, m - 1, d)).getUTCDay()')).toEqual([])
    expect(hits('width: 100%; height: 50%')).toEqual([])
    // A timestamp with its zone is the same moment everywhere.
    expect(hits("new Date('2026-11-28T07:30:00Z')")).toEqual([])
    expect(hits("new Date('2026-11-28T07:30:00+01:00')")).toEqual([])
  })
})
