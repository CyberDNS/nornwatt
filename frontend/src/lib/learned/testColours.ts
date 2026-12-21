// Colours for the tests of the chart builders: each is its own name.
import { fitColours, type FitColours } from './colours'

export const C = Object.fromEntries(Object.keys(fitColours()).map(k => [k, k])) as FitColours
