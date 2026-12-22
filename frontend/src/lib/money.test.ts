import { afterEach, describe, expect, it } from 'vitest'
import {
  currency, currencySymbol, fmtMoney, fmtPrice, fmtPricePerKwh, gainClass, moneyTickFormat, priceHover, priceScale,
  priceValue, priceValueMwh, setCurrency, withCurrency, withCurrencyDeep,
} from './money'

afterEach(() => {
  setCurrency('EUR')
})

describe('the currency', () => {
  it('is the euro until a payload names one, and when it names none or nonsense', () => {
    expect(currency.value).toBe('EUR')
    setCurrency('sek')
    expect(currency.value).toBe('SEK')
    setCurrency(undefined)
    expect(currency.value).toBe('EUR')
    setCurrency('NOT A CODE')
    expect(currency.value).toBe('EUR')
  })

  it('has the narrow symbol of Intl', () => {
    expect(['EUR', 'SEK', 'GBP', 'CHF', 'HUF'].map(c => currencySymbol(c))).toEqual(['€', 'kr', '£', 'CHF', 'Ft'])
  })
})

describe('amounts', () => {
  it('read as always for the euro', () => {
    expect(fmtMoney(-0.54)).toBe('−0.54 €')
    expect(fmtMoney(1.2, true)).toBe('+1.20 €')
    expect(fmtMoney(0)).toBe('0.00 €')
    expect(fmtMoney(0, true)).toBe('0.00 €')
    expect(fmtMoney(null)).toBe('—')
  })

  it('round to zero below half a minor unit, without a sign', () => {
    expect(fmtMoney(0.004, true)).toBe('0.00 €')
    expect(fmtMoney(-0.004)).toBe('0.00 €')
    expect(fmtMoney(0.006, true)).toBe('+0.01 €')
    expect(fmtMoney(-0.006)).toBe('−0.01 €')
    expect(gainClass(0.004)).toBe('')
    expect(gainClass(0.006)).toBe('ok')
    expect(gainClass(-0.006)).toBe('bad')
    expect(gainClass(null)).toBe('')
  })

  it('take the symbol and decimals of the currency', () => {
    expect(fmtMoney(-12.5, false, 'SEK')).toBe('−12.50 kr')
    expect(fmtMoney(3.2, true, 'GBP')).toBe('+3.20 £')
    expect(fmtMoney(1, false, 'CHF')).toBe('1.00 CHF')
    expect(fmtMoney(1234.4, true, 'HUF')).toBe('+1234 Ft')
  })

  it('round to zero at a whole forint for HUF', () => {
    setCurrency('HUF')
    expect(fmtMoney(0.4, true)).toBe('0 Ft')
    expect(fmtMoney(-0.6)).toBe('−1 Ft')
    expect(gainClass(0.4)).toBe('')
    expect(gainClass(0.6)).toBe('ok')
    expect(moneyTickFormat([0.1, 0.5])).toBe(',.0f')
  })

  it('tick in whole units once the axis spans 2', () => {
    expect(moneyTickFormat([0, 1.99])).toBe('.2f')
    expect(moneyTickFormat([-1, 1])).toBe(',.0f')
    expect(moneyTickFormat([])).toBe('.2f')
  })
})

describe('prices per kWh', () => {
  it('read in cents for the euro by default, as always', () => {
    expect(fmtPrice(0.284)).toBe('28.40 ct')
    expect(fmtPricePerKwh(0.284)).toBe('28.4 ct/kWh')
    expect(fmtPrice(undefined)).toBe('—')
    expect(priceValue(0.284)).toBeCloseTo(28.4)
    expect(priceValueMwh(284)).toBeCloseTo(28.4)
    expect(priceHover()).toBe('%{y:.1f} ct/kWh')
    expect(fmtPricePerKwh(-0.02)).toBe('-2.0 ct/kWh')
  })

  it('is in the minor unit where it is used for prices, else in the major one', () => {
    expect(fmtPrice(1.5, undefined, 'SEK')).toBe('150.00 öre')
    expect(fmtPrice(0.25, undefined, 'GBP')).toBe('25.00 p')
    expect(fmtPrice(0.3, undefined, 'CHF')).toBe('30.00 Rp')
    expect(fmtPrice(70.123, undefined, 'HUF')).toBe('70.12 Ft')
    expect(priceScale('CZK').unit).toBe('Kč')
    expect(priceScale('XAU').factor).toBe(1)
    expect(fmtPricePerKwh(70.123, undefined, 'HUF')).toBe('70.1 Ft/kWh')
  })
})

describe('texts from the server', () => {
  it('get the symbol for {currency}', () => {
    expect(withCurrency('Supplier markup ({currency}/kWh)')).toBe('Supplier markup (€/kWh)')
    expect(withCurrency('{name} · {price_per_kwh} {currency}/kWh', 'SEK')).toBe('{name} · {price_per_kwh} kr/kWh')
    expect(withCurrency('no unit')).toBe('no unit')
    expect(withCurrencyDeep({ a: ['x {currency}'], b: { label: '{currency}/kW', n: 3, z: null } }, 'GBP'))
      .toEqual({ a: ['x £'], b: { label: '£/kW', n: 3, z: null } })
  })
})
