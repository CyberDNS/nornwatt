<script>
import { defineComponent, computed, h, onMounted, onUnmounted, ref, watch } from 'vue'
import Plotly from 'plotly.js-basic-dist-min'
import { baseLayout, themeAxes } from '../lib/chartTheme.ts'
import { isDark } from '../composables/useTheme.ts'
import { wrapLines } from '../lib/format.ts'
import { Info } from '@lucide/vue'
import { RouterLink } from 'vue-router'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'

const PLT_OPT = { displayModeBar: false, responsive: true, scrollZoom: false, doubleClick: false }

function toPlotlyDate(iso) {
  const d = new Date(iso)
  const p = n => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:00`
}

function fmt(v, dec = 1) {
  return v == null ? '—' : Number(v).toFixed(dec)
}

const MODE_COLOR = {
  'run':              '#4caf7d',
  'charge_from_pv':   '#c98500',  // EV PV surplus — solar amber
  'charge_from_grid': '#00acc1',  // EV Phase 1 — teal
  'charge_phase2':    '#f57c00',  // EV Phase 2 mandatory — deep orange
  'force_charging':   '#f57c00',  // EV force charge (max speed) — deep orange
  'discharge':        '#4caf7d',
  'grid_feed_in':     '#3a9ad9',
  'idle':             'rgba(130,130,130,0.18)',
  'standby':          'rgba(130,130,130,0.18)',
}

const SOC_COLOR = '#6250d6'

function buildPowerTraces(device) {
  const steps = device.plan?.steps ?? []
  if (!steps.length) return { traces: [] }

  const xs     = steps.map(s => toPlotlyDate(s.ts))
  const ys     = steps.map(s => s.planned_kw ?? 0)
  const colors = steps.map(s => MODE_COLOR[s.mode] ?? 'rgba(130,130,130,0.18)')

  const traces = [{
    type: 'bar',
    x: xs,
    y: ys,
    marker: { color: colors },
    // The plan's reason for the slot (plugins/milp_highs/explain.py).
    customdata: steps.map(s => (s.reason ? '<br>' + wrapLines(s.reason).join('<br>') : '')),
    hovertemplate: '%{x|%H:%M}  %{y:.3f} kW%{customdata}<extra></extra>',
  }]

  // Planned state of charge: each step's value is the level at its end;
  // the line starts at the measured level.
  const socSteps = steps.filter(s => s.soc_pct != null)
  if (socSteps.length) {
    const end = i => (i + 1 < steps.length ? steps[i + 1].ts
      : new Date(new Date(steps[i].ts).getTime() + 15 * 60000).toISOString())
    const x = [], y = []
    if (device.soc_pct != null) { x.push(xs[0]); y.push(device.soc_pct) }
    steps.forEach((s, i) => {
      if (s.soc_pct == null) return
      x.push(toPlotlyDate(end(i)))
      y.push(s.soc_pct)
    })
    traces.push({
      type: 'scatter', mode: 'lines', yaxis: 'y2', x, y,
      line: { color: SOC_COLOR, width: 1.8 },
      hovertemplate: '%{x|%H:%M}  %{y:.0f} %<extra>State of charge</extra>',
    })
  }
  // A load kept between two thresholds: the value the plan expects (temperature).
  const valueSteps = steps.filter(s => s.predicted_value != null)
  if (valueSteps.length) {
    traces.push({
      type: 'scatter', mode: 'lines', yaxis: 'y2',
      x: valueSteps.map(s => toPlotlyDate(s.ts)), y: valueSteps.map(s => s.predicted_value),
      line: { color: SOC_COLOR, width: 1.8 },
      hovertemplate: `%{x|%H:%M}  %{y:.1f} ${device.unit ?? ''}<extra>Expected</extra>`,
    })
  }
  return { traces, hasSoc: socSteps.length > 0, hasValue: valueSteps.length > 0 }
}

function miniNticks(widthPx) {
  return Math.min(12, Math.max(2, Math.floor(widthPx / 55)))
}

const MiniChart = defineComponent({
  props: {
    traces:  { type: Array,  default: () => [] },
    layout:  { type: Object, default: () => ({}) },
  },
  setup(props) {
    const el = ref(null)
    let initialized = false
    let ro = null

    function buildLayout() {
      const width = el.value?.offsetWidth ?? 300
      return themeAxes({
        margin: { t: 4, r: 10, b: 36, l: 50 },
        ...baseLayout(9),
        showlegend: false,
        dragmode: false,   // small overview charts: hover only
        yaxis: { fixedrange: true },
        xaxis: {
          type: 'date',
          fixedrange: true,
          tickformat: '%H',
          tickangle: 0,
          nticks: miniNticks(width),
          minor: { dtick: 900000, ticks: 'outside', ticklen: 3 },
        },
        ...props.layout,
        yaxis: { ...props.layout.yaxis, fixedrange: true },
      })
    }

    function draw() {
      if (!el.value || !props.traces.length) return
      if (initialized) {
        Plotly.react(el.value, props.traces, buildLayout(), PLT_OPT)
      } else {
        Plotly.newPlot(el.value, props.traces, buildLayout(), PLT_OPT)
        initialized = true
      }
    }

    watch(() => [props.traces, props.layout], draw, { deep: true })
    watch(isDark, () => requestAnimationFrame(draw))

    onMounted(() => {
      draw()
      ro = new ResizeObserver(entries => {
        const w = entries[0]?.contentRect.width
        if (w && initialized) Plotly.relayout(el.value, { 'xaxis.nticks': miniNticks(w) })
      })
      ro.observe(el.value)
    })

    onUnmounted(() => {
      ro?.disconnect()
      if (el.value) Plotly.purge(el.value)
    })

    return () => h('div', { ref: el, style: { height: '120px', minWidth: 0 } })
  },
})

export default defineComponent({
  name: 'ControllableDeviceRow',
  components: { MiniChart, Info, PopoverRoot, PopoverTrigger, PopoverPortal, PopoverContent, RouterLink },
  props: {
    device: { type: Object, required: true },
    // Route of the device's page; makes the name a link.
    to: { type: String, default: null },
    // The plan's chart; off where the device's timeline shows the plan.
    chart: { type: Boolean, default: true },
  },

  setup(props) {
    const plot = computed(() => buildPowerTraces(props.device))

    const chartLayout = computed(() => ({
      yaxis: { title: 'kW' },
      bargap: 0.05,
      ...(plot.value.hasSoc ? {
        margin: { t: 4, r: 36, b: 36, l: 50 },
        yaxis2: {
          overlaying: 'y', side: 'right', range: [0, 100], fixedrange: true,
          showgrid: false, ticksuffix: ' %', tickvals: [0, 50, 100],
          tickfont: { color: SOC_COLOR },
        },
      } : plot.value.hasValue ? {
        margin: { t: 4, r: 44, b: 36, l: 50 },
        yaxis2: {
          overlaying: 'y', side: 'right', fixedrange: true, showgrid: false,
          ticksuffix: ' ' + (props.device.unit ?? ''), nticks: 4, tickfont: { color: SOC_COLOR },
        },
        // The band the value is kept in.
        shapes: [props.device.bottom_threshold, props.device.top_threshold].filter(y => y != null).map(y => ({
          type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y2', y0: y, y1: y,
          line: { color: SOC_COLOR, width: 1, dash: 'dot' },
        })),
      } : {}),
    }))

    // Nothing to draw: no power planned in any step.  One line says so
    // instead of an empty chart (a car that is not plugged in).
    const nothingPlanned = computed(() => {
      const steps = props.device.plan?.steps ?? []
      return !steps.some(s => Math.abs(s.planned_kw ?? 0) > 0.0005)
    })
    const horizonHours = computed(() => Math.round((props.device.plan?.steps ?? []).length / 4))
    const nothingText = computed(() => {
      if (props.device.category === 'vehicle') {
        return props.device.connected
          ? `No charging is planned in the next ${horizonHours.value} hours.`
          : 'Not plugged in: charging is planned once the car is connected.'
      }
      return `Nothing is planned in the next ${horizonHours.value} hours.`
    })

    const modePillClass = computed(() => {
      const m = props.device.plan?.current_mode ?? ''
      if (m === 'run' || m === 'charge_from_grid' || m === 'charge_from_pv'
          || m === 'charge_phase2' || m === 'force_charging') return 'pill pill-ok'
      if (m === 'discharge' || m === 'grid_feed_in') return 'pill pill-warn'
      return 'pill pill-off'
    })

    const modeLabel = computed(() =>
      (props.device.plan?.current_mode ?? 'unknown').replace(/_/g, ' ')
    )

    const liveValue = computed(() => {
      if (props.device.category === 'thermal_load') {
        const v = props.device.current_value
        return v != null ? `${fmt(v)} ${props.device.unit}` : '—'
      }
      const soc = props.device.soc_pct
      const pw  = props.device.power_w
      const socStr = soc != null ? `${fmt(soc, 0)}%` : '—'
      const kwStr  = pw  != null ? ` ${pw >= 0 ? '+' : ''}${fmt(pw/1000, 2)} kW` : ''
      return socStr + kwStr
    })

    const nextChange = computed(() => {
      const nc = props.device.plan?.next_change
      if (!nc) return null
      const m = nc.in_minutes
      return `→ ${nc.mode.replace(/_/g, ' ')} in ${m < 60 ? m + ' min' : fmt(m / 60, 1) + ' h'}`
    })

    const currentReason = computed(() => props.device.plan?.current_reason ?? null)

    // A car that is away but likely plugged in at its usual arrival: the plan
    // already counts on it (an expected session).
    const expectedText = computed(() => {
      const e = props.device.expected
      if (!e) return null
      const at = new Date(e.from).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      const p = e.probability == null ? '' : ` (${Math.round(e.probability * 100)} % likely)`
      return `Expected plugged in from ${at}${p} with about ${fmt(e.soc_pct, 0)} %: the plan below counts on it. `
        + 'Nothing is charged until the car is really there.'
    })

    return { plot, chartLayout, nothingPlanned, nothingText, modePillClass, modeLabel, liveValue, nextChange, currentReason, expectedText }
  },
})
</script>

<template>
  <div class="ctrl-row">
    <div class="ctrl-row-header">
      <RouterLink v-if="to" :to="to" class="ctrl-label ev-label-link">{{ device.label }}</RouterLink>
      <span v-else class="ctrl-label">{{ device.label }}</span>
      <span class="ctrl-live">{{ liveValue }}</span>
      <span :class="modePillClass">{{ modeLabel }}</span>
      <!-- Why the plan does this now: behind a button, tap or click to read. -->
      <PopoverRoot v-if="currentReason">
        <PopoverTrigger class="ctrl-why" aria-label="Why?" title="Why?">
          <Info :size="15" />
        </PopoverTrigger>
        <PopoverPortal>
          <PopoverContent side="bottom" align="start" :side-offset="4" class="ctrl-reason">
            {{ currentReason }}
          </PopoverContent>
        </PopoverPortal>
      </PopoverRoot>
      <span v-if="nextChange" class="ctrl-next">{{ nextChange }}</span>
    </div>
    <p v-if="expectedText" class="link-row-sub" style="white-space:normal;padding:2px 0 4px" data-testid="expected-session">{{ expectedText }}</p>
    <p v-if="nothingPlanned" class="link-row-sub" style="white-space:normal;padding:2px 0 8px" data-testid="nothing-planned">{{ nothingText }}</p>
    <MiniChart v-else-if="chart" :traces="plot.traces" :layout="chartLayout" />
  </div>
</template>
