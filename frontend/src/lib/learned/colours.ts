// One colour per thing, the same in every chart of a learned model: colours
// of meaning (lib/chartTheme meaning()), apart from the groups' and devices'
// colours.
import { meaning, series, withAlpha } from '../chartTheme'

export function fitColours() {
  const m = meaning()
  const n = series().neutral
  return {
    actual:   m.actual,   // measured consumption
    model:    m.model,    // what the model says
    outlier:  m.outlier,  // days the fit dropped on its own
    excluded: n,          // days removed by exclude / exclude_when
    active:   m.active,   // hourly shape on days the temperature term is active
    idle:     series().saving,  // hourly shape on the other days
    running:  withAlpha(m.actual, 0.16),  // thermal: share of a window the device ran
    ambient:  n,          // thermal: ambient input
    limit:    m.limit,    // thermal: thresholds
    power:    withAlpha(m.actual, 0.30),  // efficiency: battery power
    window:   withAlpha(m.model, 0.10),   // efficiency: balance windows
    windowAlt: withAlpha(m.model, 0.18),
    configured: n,                        // efficiency: configured value
    odometer: withAlpha(m.actual, 0.45),  // habits: energy from the odometer
    limited:  withAlpha(m.model, 0.25),   // power curve: minutes the device gave less than asked
  }
}

export type FitColours = ReturnType<typeof fitColours>
