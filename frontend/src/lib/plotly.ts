// A Plotly trace as the charts build it: the fields the code and the tests
// read are named, everything else Plotly takes is passed through.
export interface PlotTrace {
  type?: string
  mode?: string
  name?: string
  xaxis?: string
  yaxis?: string
  x?: (string | number | null)[]
  y?: (number | null | undefined)[]
  customdata?: unknown[]
  marker?: { color?: string | string[], symbol?: string | string[], size?: number | number[], [key: string]: unknown }
  line?: { color?: string, width?: number, dash?: string, shape?: string, [key: string]: unknown }
  [key: string]: unknown
}
