import type { PropType } from 'vue'
import type { PlotElement, PlotEvent } from '../composables/useTimeZoom'
import { defineComponent, ref, watch, onMounted, onUnmounted, h } from 'vue'
import Plotly from 'plotly.js-basic-dist-min'
import { baseLayout, plotColors, themeAxes } from '../lib/chartTheme'
import { autoTickStops, narrowTicks, plotFormat, plotlyLocale, plotSeparators } from '../lib/plotTime'
import { regional } from '../lib/regional'
import { isDark } from '../composables/useTheme'
import { t } from '../i18n'
import { STATIC_INTERACTION, useTimeZoom } from '../composables/useTimeZoom'

// A chart.  Interaction is deliberately small: hover for values, and on time
// axes drag / pinch / Ctrl+wheel to move and zoom in time (useTimeZoom).
// The vertical axis is fixed; there is no box zoom, selection or mode bar.
// `xspan` is emitted with the span of time shown (ms) after each zoom.
// `compact`: a small overview chart over the hours of a plan, hover only
// (no zoom, no legend, tight margins).  `narrowTime`: a time axis too narrow
// for a date at every tick: its ticks are computed for the range shown
// (lib/plotTime narrowTicks), again after each zoom and resize.

/** A Plotly trace / layout: the shapes are Plotly's own, not ours to type. */
export type PlotTrace = Record<string, unknown>
export type PlotLayout = Record<string, unknown>
type Axis = Record<string, unknown>

function fixedY(layout: PlotLayout): PlotLayout {
  const out = { ...layout }
  for (const key of Object.keys(out)) {
    if (/^yaxis\d*$/.test(key)) out[key] = { ...(out[key] as Axis), fixedrange: true }
  }
  out.xaxis = { ...(out.xaxis as Axis), fixedrange: true }   // Plotly's own drag is off; see useTimeZoom
  return out
}

const registered = new Set<string>()

/** Plotly's config with the region's locale (lib/plotTime), registered once. */
function plotConfig(): Record<string, unknown> {
  const locale = plotlyLocale()
  if (!registered.has(locale.name) && typeof Plotly.register === 'function') {
    Plotly.register(locale)
    registered.add(locale.name)
  }
  return { ...STATIC_INTERACTION.config, locale: locale.name }
}

const DATE_STRING = /^\d{4}-\d\d-\d\d/

/** The region's separators on every chart, and its ticks on a date axis
 *  that sets no format of its own. */
function regionalLayout(layout: PlotLayout, traces: PlotTrace[]): PlotLayout {
  const out: PlotLayout = { ...layout, separators: plotSeparators() }
  for (const key of Object.keys(out)) {
    if (!/^[xy]axis\d*$/.test(key)) continue
    const axis = (out[key] ?? {}) as Axis
    const letter = key[0]
    const dates = axis.type === 'date' || (axis.type == null && letter === 'x' && traces.some((t) => {
      const v = (t[letter] as unknown[] | undefined)?.[0]
      return typeof v === 'string' && DATE_STRING.test(v)
    }))
    if (dates && axis.tickformat == null && axis.tickformatstops == null) {
      out[key] = { ...axis, tickformatstops: autoTickStops() }
    }
  }
  return out
}

function mkLayout(extra: PlotLayout = {}): PlotLayout {
  return fixedY(themeAxes({
    margin: { t: 10, r: 10, b: 60, l: 50 },
    ...baseLayout(11),
    legend: { orientation: 'h', y: -0.32, font: { size: 10 } },
    barmode: extra.barmode,
    ...STATIC_INTERACTION.layout,
    ...extra,
  }))
}

function xNticks(widthPx: number, compact = false): number {
  // ~55 px per hour label; at least 3, at most 24 (a compact chart: 2 to 12)
  return compact
    ? Math.min(12, Math.max(2, Math.floor(widthPx / 55)))
    : Math.min(24, Math.max(3, Math.floor(widthPx / 55)))
}

function compactLayout(layout: PlotLayout, widthPx: number): PlotLayout {
  return themeAxes({
    margin: { t: 4, r: 10, b: 36, l: 50 },
    ...baseLayout(9),
    showlegend: false,
    dragmode: false,   // small overview charts: hover only
    xaxis: {
      type: 'date',
      fixedrange: true,
      tickformat: plotFormat('hour'),
      tickangle: 0,
      nticks: xNticks(widthPx, true),
      minor: { dtick: 900000, ticks: 'outside', ticklen: 3 },
    },
    ...layout,
    yaxis: { ...(layout.yaxis as Axis), fixedrange: true },
  })
}

/** The small unlabelled marks of a narrow time axis. */
function minorUpdate(vals: string[]): Record<string, unknown> {
  const m = minorAxis(vals)
  return Object.fromEntries(Object.entries(m).map(([k, v]) => [`xaxis.minor.${k}`, v]))
}

function minorAxis(vals: string[]) {
  return vals.length
    ? { tickmode: 'array', tickvals: vals, ticks: 'outside', ticklen: 4, tickwidth: 1, tickcolor: plotColors().text }
    : { tickmode: 'array', tickvals: [], ticks: '' }
}

export default defineComponent({
  name: 'PlotlyChart',
  props: {
    traces:  { type: Array as PropType<PlotTrace[]>, default: () => [] },
    layout:  { type: Object as PropType<PlotLayout>, default: () => ({}) },
    height:  { type: String, default: '260px' },
    barmode: { type: String, default: undefined },
    compact: { type: Boolean, default: false },
    narrowTime: { type: Boolean, default: false },
    /** What the data is of (e.g. a window of days): a change resets the zoom. */
    zoomKey: { type: [String, Number] as PropType<string | number | null>, default: null },
  },
  emits: { xspan: (_ms: number) => true },
  setup(props, { emit }) {
    const el = ref<PlotElement | null>(null)
    let initialized = false
    let ro: ResizeObserver | null = null
    let axisKey: string | null = null
    let shownZoomKey: string | number | null = props.zoomKey
    let touching = false   // the last pointer down was a finger
    let tapTimer: ReturnType<typeof setTimeout> | undefined
    const onPointer = (e: PointerEvent) => { touching = e.pointerType === 'touch' }
    const zoom = useTimeZoom()
    const xaxisOf = (): Axis => (props.layout.xaxis ?? {}) as Axis

    function buildLayout(): PlotLayout {
      if (props.compact) return regionalLayout(compactLayout(props.layout, el.value?.offsetWidth ?? 300), props.traces)
      const width = el.value?.offsetWidth ?? 600
      // A fixed tick step (dtick) wins over the width-based tick count.
      const xaxis: Axis = xaxisOf().dtick
        ? { ...xaxisOf() }
        : { ...xaxisOf(), nticks: xNticks(width) }
      if (props.narrowTime && xaxis.type === 'date' && Array.isArray(xaxis.range)) {
        const m = (props.layout.margin ?? {}) as { l?: number, r?: number }
        const ticks = narrowTicks(xaxis.range as [string, string], width - (m.l ?? 50) - (m.r ?? 10))
        if (ticks) {
          const { minorvals, ...major } = ticks
          Object.assign(xaxis, { tickmode: 'array', ...major, minor: minorAxis(minorvals) })
        }
      }
      return regionalLayout(mkLayout({ ...props.layout, xaxis, ...(props.barmode ? { barmode: props.barmode } : {}) }), props.traces)
    }

    // x-axis settings whose change makes Plotly.react extremely slow on a
    // date axis (seconds even for a handful of points) — redraw from
    // scratch instead, which takes milliseconds.
    function xAxisKey(): string {
      const x = xaxisOf()
      return JSON.stringify([x.type, x.dtick, x.tick0, x.tickformat, x.tickmode, plotlyLocale().name, regional().zone])
    }

    let shownTicks = ''
    /** A narrow time axis: its ticks for the range and width as drawn. */
    function fitTicks() {
      const node = el.value
      const a = node?._fullLayout?.xaxis
      const w = node?._fullLayout?._size.w
      if (!props.narrowTime || !node || !a || a.type !== 'date' || !w) return
      const ticks = narrowTicks(a.range as [string, string], w)
      const update = ticks
        ? { 'xaxis.tickmode': 'array', 'xaxis.tickvals': ticks.tickvals, 'xaxis.ticktext': ticks.ticktext, ...minorUpdate(ticks.minorvals) }
        : { 'xaxis.tickmode': 'auto', 'xaxis.tickvals': null, 'xaxis.ticktext': null, ...minorUpdate([]) }
      const key = JSON.stringify(update)
      if (key !== shownTicks) {
        shownTicks = key
        Plotly.relayout(node, update)
      }
    }

    function draw() {
      const node = el.value
      if (!node || !props.traces.length) return
      const key = xAxisKey()
      // Another window of time (zoomKey): the zoom of the one before is gone.
      if (props.zoomKey !== shownZoomKey) {
        shownZoomKey = props.zoomKey
        if (zoom.keptRange()) zoom.clear()
      }
      if (initialized && key !== axisKey) {
        Plotly.purge(node)
        initialized = false
        zoom.clear()   // another time scale: start from the whole range
      }
      axisKey = key
      const layout = buildLayout()
      shownTicks = ''
      if (initialized) {
        Plotly.react(node, props.traces, layout, plotConfig())
        // New data must not throw the reader out of the stretch they zoomed
        // into: drawn over the whole range first, so that the vertical scales
        // are Plotly's for the new data (a zoom in time never moves them),
        // then back to that stretch.
        const back = zoom.rezoom()
        if (back) Plotly.relayout(node, back)
        fitTicks()
      } else {
        Plotly.newPlot(node, props.traces, layout, plotConfig())
        initialized = true
        if (props.compact) return
        fitTicks()
        // A tap: Plotly shows the point's label and takes it away again with
        // the click that follows.  Show it again once the tap is over, so a
        // finger reads a value as a pointer does.
        node.on?.('plotly_click', (ev: PlotEvent) => {
          if (!touching || !ev?.points?.length || !ev.event) return
          // Where the finger was, in the pixels of the lane it touched.
          const p = ev.points[0]
          const box = node.getBoundingClientRect()
          const at = { xpx: ev.event.clientX - box.left - (p.xaxis?._offset ?? 0),
                       ypx: ev.event.clientY - box.top - (p.yaxis?._offset ?? 0) }
          const subplot = `${p.xaxis?._id ?? 'x'}${p.yaxis?._id ?? 'y'}`
          clearTimeout(tapTimer)
          tapTimer = setTimeout(() => { if (el.value) Plotly.Fx.hover(el.value, at, subplot) }, 120)
        })
        node.on?.('plotly_relayout', (ev: PlotEvent) => {
          // The ticks' own update moves nothing.
          if (Object.keys(ev ?? {}).every(k => k.startsWith('xaxis.tick'))) return
          const a = el.value?._fullLayout?.xaxis
          if (a?.range) emit('xspan', Math.abs(a.r2l(a.range[1]) - a.r2l(a.range[0])))
          fitTicks()
        })
      }
      zoom.drawn()
    }

    watch(() => [props.traces, props.layout], draw, { deep: true })
    // Text and grid colours come from the theme.
    watch(isDark, () => requestAnimationFrame(draw))
    // Another region or time zone: its separators, names and ticks (the
    // x-axis key changes with them, so the chart is drawn anew).
    watch(regional, () => requestAnimationFrame(draw))

    onMounted(() => {
      const node = el.value!
      if (!props.compact) {
        zoom.attach(node)
        node.addEventListener('pointerdown', onPointer, true)
      }
      draw()
      ro = new ResizeObserver((entries) => {
        const w = entries[0]?.contentRect.width
        if (w && initialized && !xaxisOf().dtick) {
          Plotly.relayout(node, { 'xaxis.nticks': xNticks(w, props.compact) })
          fitTicks()
        }
      })
      ro.observe(node)
    })

    onUnmounted(() => {
      ro?.disconnect()
      zoom.detach()
      clearTimeout(tapTimer)
      el.value?.removeEventListener('pointerdown', onPointer, true)
      if (el.value) Plotly.purge(el.value)
    })

    // A compact chart is the plot alone: nothing to reset.
    return () => (props.compact
      ? h('div', { ref: el, style: { height: props.height, minWidth: 0 } })
      : h('div', { class: 'chart-wrap' }, [
      h('div', { ref: el, style: { height: props.height } }),
      zoom.zoomed.value
        ? h('button', { type: 'button', class: 'chart-reset', onClick: zoom.reset }, t('shell.chart.showAll'))
        : null,
    ]))
  },
})
