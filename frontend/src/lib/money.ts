// Money and prices in the installation's currency (ISO 4217, `currency` of
// /api/status and /api/config/schema; set by composables/useStatus and the
// config UI).  Nothing is converted: every amount the server sends is in that
// currency.  The layout is the one the UI always had ("1.23 €", "28.40 ct",
// a "." as decimal separator); Intl only supplies the currency's symbol and
// its number of decimals.
import { ref } from 'vue'

const DASH = '—'

/** The installation's currency, "EUR" until the server says otherwise. */
export const currency = ref('EUR')

/** Sets the currency from a payload's `currency` (absent or invalid: EUR). */
export function setCurrency(code: string | null | undefined): void {
  const c = typeof code === 'string' ? code.trim().toUpperCase() : ''
  const next = /^[A-Z]{3}$/.test(c) && info(c) ? c : 'EUR'
  if (currency.value !== next) currency.value = next
}

interface Info { symbol: string, decimals: number }
const INFO = new Map<string, Info | null>()

/** The currency's narrow symbol and decimals as Intl knows them (null: not a currency). */
function info(code: string): Info | null {
  if (!INFO.has(code)) {
    try {
      const f = new Intl.NumberFormat('en', { style: 'currency', currency: code, currencyDisplay: 'narrowSymbol' })
      const symbol = f.formatToParts(1).find(p => p.type === 'currency')?.value ?? code
      INFO.set(code, { symbol, decimals: f.resolvedOptions().maximumFractionDigits ?? 2 })
    } catch {
      INFO.set(code, null)
    }
  }
  return INFO.get(code) ?? null
}
const infoOf = (code: string): Info => info(code) ?? { symbol: code, decimals: 2 }

/** The symbol of amounts: "€", "kr", "£", "CHF", "Ft". */
export function currencySymbol(code = currency.value): string {
  return infoOf(code).symbol
}

/** The decimals of an amount: 2, 0 for HUF, JPY, ISK. */
export function moneyDecimals(code = currency.value): number {
  return infoOf(code).decimals
}

/** The smallest amount shown (one minor unit): 0.01, 1 for HUF. */
export function minorUnit(code = currency.value): number {
  return 10 ** -moneyDecimals(code)
}

/** Whether *v* rounds to zero at the currency's decimals (less than half a minor unit). */
export function roundsToZero(v: number, code = currency.value): boolean {
  return Number(Math.abs(v).toFixed(moneyDecimals(code))) === 0
}

/** An amount: "−0.54 €", "12 Ft"; *signed* adds "+" to gains.  What rounds
 *  to zero is "0.00 €" without a sign. */
export function fmtMoney(v: number | null | undefined, signed = false, code = currency.value): string {
  if (v == null) return DASH
  const { symbol, decimals } = infoOf(code)
  const s = `${Math.abs(v).toFixed(decimals)} ${symbol}`
  if (roundsToZero(v, code)) return s
  return (v < 0 ? '−' : signed ? '+' : '') + s
}

/** The colour class of a gain or loss: nothing when it rounds to zero. */
export function gainClass(v: number | null | undefined): string {
  if (v == null || roundsToZero(v)) return ''
  return v > 0 ? 'ok' : 'bad'
}

/** The d3 tick format of a money axis over *values*: whole units once it
 *  spans 2 or more (always for a currency without decimals). */
export function moneyTickFormat(values: (number | null | undefined)[], code = currency.value): string {
  if (moneyDecimals(code) === 0) return ',.0f'
  const known = values.filter((v): v is number => v != null && Number.isFinite(v))
  if (!known.length) return '.2f'
  return Math.max(0, ...known) - Math.min(0, ...known) >= 2 ? ',.0f' : '.2f'
}

// ── Prices per kWh ──────────────────────────────────────────────────────────

/** Prices per kWh are said in the minor unit, as the euro's "ct": the minor
 *  unit's name per currency.  A currency without one here (CZK, HUF, ISK, …
 *  or unknown) shows its major unit. */
export const MINOR_UNITS: Readonly<Record<string, string>> = {
  EUR: 'ct', USD: '¢', GBP: 'p', CHF: 'Rp', SEK: 'öre', NOK: 'øre', DKK: 'øre', PLN: 'gr', RON: 'bani',
}

/** Currencies whose prices per kWh are tens of major units: fewer decimals. */
const LARGE = new Set(['HUF', 'ISK', 'RSD', 'MKD', 'ALL', 'JPY', 'KRW'])

/** How prices per kWh are scaled and named, for figures and chart axes:
 *  shown = price × `factor` in `unit` ("ct"), `perKwh` "ct/kWh"; `decimals`
 *  for a single figure, `short` for charts and tables. */
export interface PriceScale { factor: number, unit: string, perKwh: string, decimals: number, short: number }

export function priceScale(code = currency.value): PriceScale {
  const minor = MINOR_UNITS[code]
  if (minor != null && moneyDecimals(code) > 0) return { factor: 10 ** moneyDecimals(code), unit: minor, perKwh: `${minor}/kWh`, decimals: 2, short: 1 }
  const unit = currencySymbol(code)
  const large = LARGE.has(code) || moneyDecimals(code) === 0
  return { factor: 1, unit, perKwh: `${unit}/kWh`, decimals: large ? 2 : 3, short: large ? 1 : 2 }
}

/** A price per kWh in the shown unit (charts): 0.284 → 28.4 (ct). */
export function priceValue(perKwh: number, code = currency.value): number {
  return perKwh * priceScale(code).factor
}

/** A price per MWh (price forecasts) in the shown unit per kWh. */
export function priceValueMwh(perMwh: number | null | undefined, code = currency.value): number | null {
  return perMwh == null ? null : (perMwh / 1000) * priceScale(code).factor
}

/** A price, briefly: 0.2840 → "28.40 ct", "1.500 kr", "70.12 Ft". */
export function fmtPrice(perKwh: number | null | undefined, decimals?: number, code = currency.value): string {
  if (perKwh == null) return DASH
  const s = priceScale(code)
  return `${(Number(perKwh) * s.factor).toFixed(decimals ?? s.decimals)} ${s.unit}`
}

/** A price with its unit per kWh: 0.284 → "28.4 ct/kWh" (*decimals*: the scale's short ones). */
export function fmtPricePerKwh(perKwh: number | null | undefined, decimals?: number, code = currency.value): string {
  if (perKwh == null) return DASH
  const s = priceScale(code)
  return `${(Number(perKwh) * s.factor).toFixed(decimals ?? s.short)} ${s.perKwh}`
}

/** A plotly hover format of a scaled price: "%{y:.1f} ct/kWh". */
export function priceHover(field = 'y', code = currency.value): string {
  const s = priceScale(code)
  return `%{${field}:.${s.short}f} ${s.perKwh}`
}

// ── Texts from the server ───────────────────────────────────────────────────

/** *text* with `{currency}` replaced by the currency's symbol ("Markup (€/kWh)"). */
export function withCurrency(text: string, code = currency.value): string {
  return text.includes('{currency}') ? text.replaceAll('{currency}', currencySymbol(code)) : text
}

/** *value* (JSON data, e.g. the config schema) with `{currency}` replaced in every string. */
export function withCurrencyDeep<T>(value: T, code = currency.value): T {
  if (typeof value === 'string') return withCurrency(value, code) as T
  if (Array.isArray(value)) return value.map(v => withCurrencyDeep(v, code)) as T
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, withCurrencyDeep(v, code)])) as T
  }
  return value
}
