// The levels of a battery's minimum gain per traded kWh (trade_margin_per_kwh).
export type TradeLevel = 'careful' | 'balanced' | 'maximum' | 'own'

/** Euros per kWh; in another currency times the server's money scale. */
const EUR: Record<Exclude<TradeLevel, 'own'>, number> = { careful: 0.10, balanced: 0.05, maximum: 0 }

export function levelValue(level: Exclude<TradeLevel, 'own'>, scale: number): number {
  return Number((EUR[level] * scale).toPrecision(3))
}

/** The level of a stored value.  Unset, the server takes the balanced gain for
 *  a battery whose wear is known (price and cycle life), else none. */
export function levelOf(value: unknown, wearKnown: boolean, scale: number): TradeLevel {
  if (typeof value !== 'number') return wearKnown ? 'balanced' : 'maximum'
  const same = (Object.keys(EUR) as Exclude<TradeLevel, 'own'>[]).find(l => Math.abs(levelValue(l, scale) - value) < 1e-9)
  return same ?? 'own'
}
