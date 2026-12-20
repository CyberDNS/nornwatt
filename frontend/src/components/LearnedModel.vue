<script>
import { defineComponent, ref, computed } from 'vue'
import { RouterLink } from 'vue-router'
import { refitLearned } from '../api.js'
import PlotlyChart from './PlotlyChart.js'
import { meaning, series, withAlpha } from '../lib/chartTheme.ts'
import { learnedStatus, onPowerText } from '../lib/learned'
import { curveHeadline, curveSubline, curveTraces as powerCurveTraces, curveWhere } from '../lib/powerCurve'
import { fmtDateTime, fmtTime } from '../lib/format.ts'
import { cycleMarks, cycleTimesText } from '../lib/cycle'
import DayClassesPanel from './DayClassesPanel.vue'
import BorrowedValue from './BorrowedValue.vue'

// Everything learned about one device (one entry of /api/learned), ordered
// from what is useful every day to how the model works.

// One colour per thing, the same in every chart: colours of meaning
// (lib/chartTheme meaning()), apart from the groups' and devices' colours.
function fitColours() {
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

const WEEKDAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
// core/day_types: the fixed set, in its order, and how each is shown.
const DAY_TYPE_NAMES = {
  working_away: 'Working day', home_office: 'Home office', day_off: 'Day off',
  public_holiday: 'Public holiday', away: 'Away', journey: 'Journey',
}
const NO_TRIP_WITHOUT_DAYS = new Set(['public_holiday', 'day_off'])
const NOT_LEARNED = new Set(['away', 'journey'])
const QUANTILE_TEXT = { 50: 'a typical day (P50)', 80: 'a busier day (P80)', 95: 'almost every day (P95)' }

const RANGES = [
  { days: 30,  label: '30 d' },
  { days: 90,  label: '90 d' },
  { days: 365, label: '1 y' },
  { days: 0,   label: 'All' },
]

const fmt = (v, dec = 1) => (v == null ? '—' : Number(v).toFixed(dec))

function toPlotlyDate(iso) {
  const d = new Date(iso)
  const p = n => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:00:00`
}

// Thermal series are 15-minute points: keep the minutes.
function toPlotlyMinute(iso) {
  const d = new Date(iso)
  const p = n => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:00`
}

function hinge(model, t) {
  return model.direction === 'cooling'
    ? Math.max(0, t - model.base_temp)
    : Math.max(0, model.base_temp - t)
}

export default defineComponent({
  name: 'LearnedModel',
  components: { RouterLink, PlotlyChart, DayClassesPanel, BorrowedValue },
  props: {
    item: { type: Object, required: true },   // one entry of /api/learned
    // What to show: 'forecast' — what the model expects for the next days
    // (the future); 'learned' — the model and how well it fitted (the past);
    // 'all' — both.
    part: { type: String, default: 'all' },
  },
  emits: ['refresh'],

  setup(props, { emit }) {
    const item = computed(() => props.item)
    const error = ref('')
    const busy = ref(false)
    const rangeDays = ref(90)
    const model = computed(() => item.value?.model ?? null)
    const isTemp = computed(() => model.value?.mode === 'temperature')
    const isThermal = computed(() => item.value?.kind === 'thermal')
    const isEfficiency = computed(() => item.value?.kind === 'efficiency')
    const isPv = computed(() => item.value?.kind === 'pv')
    const isHabits = computed(() => item.value?.kind === 'habits')
    const isPowerCurve = computed(() => item.value?.kind === 'power_curve')
    const isOnPower = computed(() => item.value?.kind === 'on_power')
    const showForecast = computed(() => props.part !== 'learned')
    const showLearned = computed(() => props.part !== 'forecast')

    async function refit() {
      if (busy.value) return
      busy.value = true
      try {
        await refitLearned(item.value.id)
        error.value = ''
        emit('refresh')
      } catch (e) {
        error.value = String(e.message ?? e)
      } finally {
        busy.value = false
      }
    }

    // ── summary ──────────────────────────────────────────────────────────
    const counts = computed(() => {
      const c = { used: 0, outlier: 0, excluded: 0, no_temp: 0 }
      for (const d of item.value?.days ?? []) c[d.status] = (c[d.status] ?? 0) + 1
      return c
    })

    const formula = computed(() => {
      const m = model.value
      if (!m) return '—'
      if (m.mode === 'temperature') {
        const side = m.direction === 'cooling' ? 'above' : 'below'
        return `${fmt(m.floor_kwh)} kWh/day + ${fmt(m.slope_kwh_per_k, 2)} kWh per °C ${side} ${fmt(m.base_temp)} °C`
      }
      const l = m.level_kwh ?? {}
      if (l.weekday != null && l.weekend != null) {
        return `${fmt(l.weekday)} kWh on weekdays, ${fmt(l.weekend)} kWh on weekends`
      }
      return `${fmt(l.all)} kWh/day`
    })

    const fittedAt = computed(() => {
      const at = model.value?.fitted_at ?? item.value?.fitted_at
      return at ? fmtDateTime(at) : '—'
    })

    // "Sat 28.11." for a day given as 2026-11-28.
    const dayLabel = iso => {
      const d = new Date(iso + 'T12:00:00')
      return Number.isNaN(d.getTime()) ? iso : `${['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][d.getDay()]} ${String(d.getDate()).padStart(2, '0')}.${String(d.getMonth() + 1).padStart(2, '0')}.`
    }

    const statusPill = computed(() => learnedStatus(item.value))

    // ── chart 1: daily energy against temperature ────────────────────────
    const scatterTraces = computed(() => {
      const m = model.value
      const days = (item.value?.days ?? []).filter(d => d.temp != null)
      if (!m || !isTemp.value || !days.length) return []
      const pts = (status, name, marker) => {
        const rows = days.filter(d => d.status === status)
        return {
          name: `${name} (${rows.length})`, type: 'scatter', mode: 'markers', marker,
          x: rows.map(d => d.temp), y: rows.map(d => d.kwh), text: rows.map(d => d.date),
          hovertemplate: '%{text}<br>%{x:.1f} °C · %{y:.1f} kWh<extra>' + name + '</extra>',
        }
      }
      const temps = days.map(d => d.temp)
      const lo = Math.floor(Math.min(...temps)), hi = Math.ceil(Math.max(...temps))
      const xs = []
      for (let t = lo; t <= hi; t += 0.5) xs.push(t)
      return [
        pts('excluded', 'Excluded', { color: fitColours().excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
        pts('used', 'Used for training', { color: fitColours().actual, size: 6, opacity: 0.65 }),
        pts('outlier', 'Dropped as outlier', { color: fitColours().outlier, size: 9, symbol: 'diamond-open', line: { width: 2 } }),
        {
          name: 'Model', type: 'scatter', mode: 'lines', line: { color: fitColours().model, width: 2.5 },
          x: xs, y: xs.map(t => m.floor_kwh + m.slope_kwh_per_k * hinge(m, t)),
          hovertemplate: '%{x:.1f} °C · %{y:.1f} kWh<extra>Model</extra>',
        },
      ].filter(t => t.x.length)
    })

    // ── chart 2: hourly shape ────────────────────────────────────────────
    const shapeTraces = computed(() => {
      const shapes = model.value?.shapes ?? {}
      const hours = Array.from({ length: 24 }, (_, h) => h)
      const line = (key, name, color, dash) => shapes[key] && {
        name, type: 'scatter', mode: 'lines', line: { color, width: 2, dash },
        x: hours, y: shapes[key].map(v => v * 100),
        hovertemplate: '%{x}:00 · %{y:.1f} % of the day<extra>' + name + '</extra>',
      }
      const active = model.value?.direction === 'cooling' ? 'Cooling day' : 'Heating day'
      const traces = isTemp.value
        ? [
            line('active|weekday', `${active}, weekday`, fitColours().active, 'solid') ?? line('active', active, fitColours().active, 'solid'),
            line('active|weekend', `${active}, weekend`, fitColours().active, 'dot'),
            line('idle|weekday', 'Mild day, weekday', fitColours().idle, 'solid') ?? line('idle', 'Mild day', fitColours().idle, 'solid'),
            line('idle|weekend', 'Mild day, weekend', fitColours().idle, 'dot'),
          ]
        : [
            line('weekday', 'Weekday', fitColours().active, 'solid') ?? line('all', 'All days', fitColours().active, 'solid'),
            line('weekend', 'Weekend', fitColours().active, 'dot'),
          ]
      return traces.filter(Boolean)
    })

    // ── chart 3: actual vs model over time ───────────────────────────────
    const seriesTraces = computed(() => {
      let days = item.value?.days ?? []
      if (!days.length) return []
      if (rangeDays.value) days = days.slice(-rangeDays.value)
      const trained = days.filter(d => d.status === 'used' || d.status === 'no_temp' || d.status === 'suspect')
      const mark = (status, name, marker) => {
        const rows = days.filter(d => d.status === status)
        return {
          name, type: 'scatter', mode: 'markers', marker,
          x: rows.map(d => d.date), y: rows.map(d => d.kwh),
          hovertemplate: '%{x|%d.%m.%Y} · %{y:.1f} kWh<extra>' + name + '</extra>',
        }
      }
      const modelled = days.filter(d => d.model_kwh != null)
      return [
        {
          name: 'Actual', type: 'scatter', mode: 'lines', line: { color: fitColours().actual, width: 2 },
          x: trained.map(d => d.date), y: trained.map(d => d.kwh), connectgaps: false,
          hovertemplate: '%{x|%d.%m.%Y} · %{y:.1f} kWh<extra>Actual</extra>',
        },
        {
          name: 'Model', type: 'scatter', mode: 'lines', line: { color: fitColours().model, width: 2 },
          x: modelled.map(d => d.date), y: modelled.map(d => d.model_kwh),
          hovertemplate: '%{x|%d.%m.%Y} · %{y:.1f} kWh<extra>Model</extra>',
        },
        mark('excluded', 'Excluded', { color: fitColours().excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
        mark('outlier', 'Dropped as outlier', { color: fitColours().outlier, size: 9, symbol: 'diamond-open', line: { width: 2 } }),
        mark('suspect', 'Snow or fog on the panels', { color: fitColours().excluded, size: 7, symbol: 'x-thin-open', line: { width: 1.5 } }),
      ].filter(t => t.x.length)
    })

    // ── chart 4: forecast ────────────────────────────────────────────────
    const forecastTraces = computed(() => {
      const pts = item.value?.forecast?.points ?? []
      if (!pts.length) return []
      return [{
        name: 'Forecast', type: 'scatter', mode: 'lines',
        line: { color: fitColours().model, width: 2, shape: 'hv' },
        // The first hours may be 15-minute points (short-term cycle forecast).
        x: pts.map(p => toPlotlyMinute(p.t)), y: pts.map(p => p.kw),
        hovertemplate: '%{x|%a %H:%M} · %{y:.2f} kW<extra></extra>',
      }]
    })
    const forecastDays = computed(() => item.value?.forecast?.days ?? [])

    // ── on/off cycle (short-term forecast of a cycling device) ───────────
    const cycle = computed(() => item.value?.cycle ?? null)
    const cycleModel = computed(() => cycle.value?.model ?? null)
    const cycleSince = computed(() => {
      const c = cycle.value
      if (!c?.used || !c.since) return ''
      return fmtTime(c.since)
    })
    // When the current run or pause likely ends (and the next run starts).
    const cycleTimes = computed(() => (cycle.value?.used ? cycleTimesText(cycle.value) : ''))
    // The forecast chart: the window the cycle corrects and the expected stop or start.
    const forecastMarks = computed(() => {
      const c = cycle.value
      if (!c?.used || !c.until) return null
      return cycleMarks(c, c.at ?? new Date().toISOString(), 0, 1, fitColours().model)
    })
    const forecastLayout = computed(() => ({
      xaxis: { type: 'date', tickformat: '%H' }, yaxis: { title: 'kW', rangemode: 'tozero' },
      shapes: forecastMarks.value?.shapes ?? [], annotations: forecastMarks.value?.annotations ?? [],
    }))
    
    // ── thermal models (threshold devices) ───────────────────────────────
    const tUnit = computed(() => item.value?.unit ?? '')
    const rate = v => (v == null ? '—' : `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(3)} ${tUnit.value}/h`)
    const thermalModes = computed(() => Object.keys(item.value?.rates?.running_per_h ?? {}))
    const modeName = m => ({ cool: 'Cooling', heat: 'Heating' }[m] ?? m)
    // Start-up loss: the running time (and energy) each start loses.
    const startLoss = computed(() => item.value?.start_loss ?? null)
    const startLossModes = computed(() => Object.entries(startLoss.value?.modes ?? {}))
    const thermalForm = computed(() => {
      const m = model.value
      if (!m) return '—'
      if (m.form === 'ambient') {
        return `Pulled towards ambient at ${fmt(m.a * 100, 1)} %/h of the gap`
          + (m.ambient_mean != null ? ` (rates at ${fmt(m.ambient_mean)} ${tUnit.value} ambient)` : '')
      }
      if (m.form === 'equilibrium' && m.equilibrium != null) {
        return `Drifts towards ${fmt(m.equilibrium)} ${tUnit.value} at ${fmt(m.a * 100, 1)} %/h of the gap`
          + ' (learned from the device\'s own history, no ambient input)'
      }
      return 'Constant rates (no ambient input)'
    })
    // "equilibrium" form: the value the device drifts towards while off, how
    // fast (share of the gap per hour, and its time constant), and the drift
    // at the thresholds and in the middle of the band.
    const relax = computed(() => {
      const r = item.value?.rates
      if (r?.equilibrium == null) return null
      return {
        equilibrium: r.equilibrium,
        rate: r.relax_per_h,
        hours: r.relax_per_h > 0 ? 1 / r.relax_per_h : null,
        at: r.drift_at ?? [],
      }
    })
    const thermalTraces = computed(() => {
      // Break the lines where history has a gap (missing windows).
      const rows = []
      let prev = null
      for (const r of item.value?.series ?? []) {
        const t = new Date(r.t).getTime()
        if (prev != null && t - prev > 16 * 60000) {
          rows.push({ t: new Date(prev + 60000).toISOString(), value: null, model: null, on: {}, ambient: null })
        }
        rows.push(r)
        prev = t
      }
      if (!rows.length) return []
      const x = rows.map(r => toPlotlyMinute(r.t))
      const on = rows.map(r => Object.values(r.on ?? {}).reduce((a, b) => a + b, 0))
      const traces = [
        // Each point ends its 15-minute window: draw the bar over that window.
        { name: 'Device running', type: 'bar', x, y: on, yaxis: 'y2', marker: { color: fitColours().running },
          width: 15 * 60000, offset: -15 * 60000,
          hovertemplate: '%{x|%d.%m. %H:%M} · ran %{y:.0%} of 15 min<extra></extra>' },
        { name: 'Measured', type: 'scatter', mode: 'lines', x, y: rows.map(r => r.value),
          line: { color: fitColours().actual, width: 2, shape: 'hv' },
          hovertemplate: '%{x|%d.%m. %H:%M} · %{y:.2f} ' + tUnit.value + '<extra>Measured</extra>' },
        { name: 'Model', type: 'scatter', mode: 'lines', x, y: rows.map(r => r.model),
          line: { color: fitColours().model, width: 2, dash: 'dot' },
          hovertemplate: '%{x|%d.%m. %H:%M} · %{y:.2f} ' + tUnit.value + '<extra>Model</extra>' },
      ]
      if (rows.some(r => r.ambient != null)) {
        traces.push({ name: 'Ambient', type: 'scatter', mode: 'lines', x, y: rows.map(r => r.ambient),
          line: { color: fitColours().ambient, width: 1.5 },
          hovertemplate: '%{x|%d.%m. %H:%M} · %{y:.2f} ' + tUnit.value + '<extra>Ambient</extra>' })
      }
      return traces
    })
    const thermalLayout = computed(() => {
      const it = item.value ?? {}
      const line = y => ({ type: 'line', xref: 'paper', x0: 0, x1: 1, y0: y, y1: y,
                           line: { color: fitColours().limit, width: 1, dash: 'dash' } })
      return {
        xaxis: { type: 'date', tickformat: '%d.%m. %H:%M' },
        yaxis: { title: it.unit || 'value' },
        yaxis2: { overlaying: 'y', side: 'right', range: [0, 4], showgrid: false, showticklabels: false },
        shapes: [line(it.bottom_threshold), line(it.top_threshold)],
        barmode: 'overlay', bargap: 0,
      }
    })

    // ── battery efficiency ───────────────────────────────────────────────
    const pct = (v, dec = 1) => (v == null ? '—' : `${(v * 100).toFixed(dec)} %`)
    const bal = computed(() => item.value?.balance ?? null)
    // Battery-side power: the inverter measured directly (core/battery_conversion).
    const measured = computed(() => item.value?.measured ?? null)
    const lossText = (c, d) =>
      c === d ? `${fmt(c ?? 0, 0)} W` : `${fmt(c ?? 0, 0)} / ${fmt(d ?? 0, 0)} W`
    // Each window with what the fitted model leaves unexplained (kWh).
    const windowsNewestFirst = computed(() => {
      const b = bal.value
      return [...(item.value?.windows ?? [])].reverse().map(w => {
        const hours = (new Date(w.end).getTime() - new Date(w.start).getTime()) / 3600000
        // The fixed loss while converting counts for the hours the window
        // charged or discharged (unknown for windows from hourly rows).
        // With the conversion measured at the battery the efficiency is per direction.
        const m = b?.efficiency_given ? item.value?.measured : null
        const etaC = m?.charge?.efficiency ?? b?.efficiency
        const etaD = m?.discharge?.efficiency ?? b?.efficiency
        const resid = b
          ? etaC * (w.energy_in_kwh - (b.charge_loss_w ?? 0) / 1000 * (w.charge_hours ?? 0))
            - (w.energy_out_kwh + (b.discharge_loss_w ?? 0) / 1000 * (w.discharge_hours ?? 0)) / etaD
            - b.self_consumption_w / 1000 * hours - (w.delta_stored_kwh ?? 0)
          : null
        return { ...w, hours, resid }
      })
    })
    const socTraces = computed(() => {
      const rows = item.value?.series ?? []
      if (!rows.length) return []
      const x = rows.map(r => toPlotlyMinute(r.t))
      return [
        { name: 'Power (kW, + charging)', type: 'bar', x, y: rows.map(r => r.power_w / 1000), yaxis: 'y2',
          marker: { color: fitColours().power }, width: 15 * 60000, offset: 0,
          hovertemplate: '%{x|%d.%m. %H:%M} · %{y:.2f} kW<extra>Power</extra>' },
        { name: 'SoC', type: 'scatter', mode: 'lines', x, y: rows.map(r => r.soc_pct),
          line: { color: fitColours().actual, width: 2, shape: 'hv' },
          hovertemplate: '%{x|%d.%m. %H:%M} · %{y:.0f} %<extra>SoC</extra>' },
      ]
    })
    const socLayout = computed(() => {
      const rows = item.value?.series ?? []
      const first = rows.length ? new Date(rows[0].t).getTime() : 0
      const shapes = (item.value?.windows ?? [])
        .filter(w => new Date(w.end).getTime() >= first)
        .map((w, i) => ({ type: 'rect', xref: 'x', yref: 'paper', y0: 0, y1: 1,
                          x0: toPlotlyMinute(w.start), x1: toPlotlyMinute(w.end),
                          fillcolor: i % 2 ? fitColours().window : fitColours().windowAlt, line: { width: 0 }, layer: 'below' }))
      // Symmetric power axis: its zero sits at 50 % SoC.
      const kw = Math.max(0.5, ...rows.map(r => Math.abs(r.power_w) / 1000)) * 1.05
      return {
        xaxis: { type: 'date', tickformat: '%d.%m. %H:%M' },
        yaxis: { title: 'SoC (%)', range: [0, 100] },
        yaxis2: { overlaying: 'y', side: 'right', showgrid: false, zeroline: true, range: [-kw, kw], ticksuffix: ' kW' },
        shapes, bargap: 0, margin: { t: 10, r: 55, b: 60, l: 50 },
      }
    })

    // ── PV: learned from the measured production ────────────────────────
    const pvForecastTraces = computed(() => {
      const pts = item.value?.forecast?.points ?? []
      if (!pts.length) return []
      const x = pts.map(p => toPlotlyDate(p.t))
      const traces = [
        {
          name: 'Cloud cover', type: 'bar', yaxis: 'y2', marker: { color: 'rgba(141,152,145,.18)' },
          x, y: pts.map(p => p.cloud), hovertemplate: '%{x|%a %H:%M} · %{y:.0f} %<extra>Cloud cover</extra>',
        },
        {
          name: 'Forecast', type: 'scatter', mode: 'lines', line: { color: fitColours().model, width: 2, shape: 'hv' },
          x, y: pts.map(p => p.kw), hovertemplate: '%{x|%a %H:%M} · %{y:.2f} kW<extra>Forecast</extra>',
        },
      ]
      if (pts.some(p => Math.abs(p.kw - p.model_kw) > 0.01)) {
        traces.push({
          name: 'Before the correction', type: 'scatter', mode: 'lines',
          line: { color: fitColours().model, width: 1.5, dash: 'dot', shape: 'hv' },
          x, y: pts.map(p => p.model_kw), hovertemplate: '%{x|%a %H:%M} · %{y:.2f} kW<extra>Before the correction</extra>',
        })
      }
      return traces
    })
    const azimuthText = az => (az == null ? '—' : az === 0 ? 'south'
      : `${fmt(Math.abs(az), 0)}° ${az < 0 ? 'east' : 'west'} of south`)
    const shadedBins = computed(() => Object.values(model.value?.shading ?? {}).filter(v => v < 0.9).length)

    // ── car: driving habits ─────────────────────────────────────────────
    const habitRows = computed(() => {
      const w = model.value?.weekdays ?? {}
      return [1, 2, 3, 4, 5, 6, 7].map(d => ({ name: WEEKDAY_NAMES[d - 1], ...(w[d] ?? w[String(d)] ?? {}), wd: d }))
    })
    const share = v => (v == null ? '—' : `${Math.round(v * 100)} %`)
    // Where a habit's value came from when it had none of its own.
    const from = (r, name) => r.origin?.[name] ?? null
    const anyBorrowed = rows => rows.some(r => r.origin && Object.keys(r.origin).length)
    const weekdayBorrowed = computed(() => anyBorrowed(habitRows.value))
    const typeBorrowed = computed(() => anyBorrowed(dayTypeRows.value))
    // Per day type: all its days, then each weekday with enough days of it;
    // a type with too few days says what the plan uses instead.
    const dayTypeRows = computed(() => {
      const m = model.value ?? {}
      const counts = {}
      for (const d of item.value?.days ?? []) if (d.day_type) counts[d.day_type] = (counts[d.day_type] ?? 0) + 1
      const out = []
      for (const [type, name] of Object.entries(DAY_TYPE_NAMES)) {
        const alone = m.types?.[type]
        const byWd = m.by_type?.[type] ?? {}
        if (!counts[type] && !alone) continue
        if (NOT_LEARNED.has(type)) {
          out.push({ key: type, type: name, weekday: 'All days', days: counts[type], note: 'not learned from (no normal day)' })
          continue
        }
        if (!alone) {
          out.push({ key: type, type: name, weekday: 'All days', days: counts[type],
            note: NO_TRIP_WITHOUT_DAYS.has(type) ? 'too few days: no trip expected' : 'too few days: the weekday model' })
          continue
        }
        out.push({ ...alone, key: type, type: name, weekday: 'All days', wd: 0 })
        for (const wd of [1, 2, 3, 4, 5, 6, 7]) {
          const h = byWd[wd] ?? byWd[String(wd)]
          if (h) out.push({ ...h, key: `${type}-${wd}`, type: '', weekday: WEEKDAY_NAMES[wd - 1], wd })
        }
      }
      return out
    })
    const quantileText = computed(() => QUANTILE_TEXT[item.value?.settings?.need_quantile] ?? QUANTILE_TEXT[80])
    const habitDays = computed(() => (item.value?.days ?? []).filter(d => d.kwh != null))
    const habitTraces = computed(() => {
      const days = habitDays.value
      if (!days.length) return []
      const group = (name, color, keep) => {
        const rows = days.filter(keep)
        return rows.length ? {
          // An explicit width: a trace with a single day would get almost none.
          name, type: 'bar', marker: { color }, x: rows.map(d => d.day), y: rows.map(d => d.kwh),
          width: rows.map(() => 0.8 * 86400000),
          customdata: rows.map(d => (d.km == null ? '' : ` · ${fmt(d.km, 0)} km`)),
          hovertemplate: '%{x|%a %d.%m.} · %{y:.1f} kWh%{customdata}<extra>' + name + '</extra>',
        } : null
      }
      return [
        group('From the SoC', fitColours().actual, d => d.source === 'soc' && !d.outlier && !d.excluded),
        group('From the odometer', fitColours().odometer, d => d.source === 'odometer' && !d.outlier && !d.excluded),
        group('Long trip (left out)', fitColours().outlier, d => d.outlier),
        group('Excluded', fitColours().excluded, d => d.excluded && !d.outlier),
      ].filter(Boolean)
    })
    const habitLayout = {
      barmode: 'overlay', bargap: 0.15,
      xaxis: { type: 'date', tickformat: '%a %d.%m.' },
      yaxis: { title: 'kWh per day' },
    }

    // Power curve: the learned limits per 5 % SoC bin against the configured
    // limit (a car's own; lib/powerCurve), with the minutes behind it.
    const curveDirections = computed(() => item.value?.directions ?? [])
    const curveName = d => (d.direction === 'charge' ? 'Charging' : 'Discharging')
    const curveTraces = d => powerCurveTraces(d, item.value?.device_kind, fitColours())
    const curveLayout = {
      xaxis: { title: 'SoC %', range: [0, 100] },
      yaxis: { title: 'kW', rangemode: 'tozero' },
      yaxis2: { overlaying: 'y', side: 'right', showgrid: false, title: 'minutes', rangemode: 'tozero' },
      legend: { orientation: 'h', y: -0.25 },
      bargap: 0.1,
    }
    const curveValue = d => curveHeadline(d, item.value?.device_kind)
    const curveSub = d => curveSubline(d, item.value?.device_kind)

    // ── switched load: power while on ──
    const onPower = computed(() => onPowerText(item.value))
    const onPowerTraces = computed(() => {
      const runs = (item.value?.recent_runs ?? []).filter(r => r.median_w != null)
      return [{
        type: 'bar', name: 'Median while running',
        x: runs.map(r => r.start), y: runs.map(r => r.median_w),
        customdata: runs.map(r => Math.round(r.running_h * 60)),
        hovertemplate: '%{y:.0f} W · %{customdata} min running<extra></extra>',
        marker: { color: fitColours().actual },
      }, ...(item.value?.learned_w != null ? [{
        type: 'scatter', mode: 'lines', name: 'Learned', x: [runs[0]?.start, runs.at(-1)?.start],
        y: [item.value.learned_w, item.value.learned_w], line: { color: fitColours().model, width: 2 },
      }] : []), ...(item.value?.configured_w != null ? [{
        type: 'scatter', mode: 'lines', name: 'Configured', x: [runs[0]?.start, runs.at(-1)?.start],
        y: [item.value.configured_w, item.value.configured_w],
        line: { color: fitColours().configured, width: 2, dash: 'dot' },
      }] : [])]
    })
    const onPowerLayout = {
      margin: { t: 10, r: 10, b: 40, l: 50 },
      yaxis: { title: 'W', rangemode: 'tozero' },
      legend: { orientation: 'h', y: -0.25 },
      bargap: 0.3,
    }

    const excludedDays = computed(() =>
      (item.value?.days ?? []).filter(d => d.status === 'excluded' || d.status === 'outlier').reverse())

    return {
      item, model, cycle, cycleModel, cycleSince, cycleTimes, forecastLayout, isTemp, isThermal, isEfficiency, isPv, isHabits, isPowerCurve, isOnPower, onPower, onPowerTraces, onPowerLayout, showForecast, showLearned, error, busy, refit,
      curveDirections, curveName, curveTraces, curveLayout, curveValue, curveSub, curveWhere,
      habitRows, dayTypeRows, habitTraces, habitLayout, share, quantileText, from, weekdayBorrowed, typeBorrowed,
      pvForecastTraces, azimuthText, shadedBins,
      pct, bal, measured, lossText, windowsNewestFirst, socTraces, socLayout,
      tUnit, rate, thermalModes, modeName, thermalForm, relax, thermalTraces, thermalLayout,
      startLoss, startLossModes,
      counts, formula, fittedAt, statusPill, fmt, fmtDateTime, dayLabel,
      scatterTraces, shapeTraces, seriesTraces, forecastTraces, forecastDays, excludedDays,
      rangeDays, RANGES,
    }
  },
})
</script>

<template>
  <div class="learned" data-testid="learned-model">
    <div v-if="showLearned" class="learn-head">
      <span :class="['pill', statusPill.cls]">{{ statusPill.text }}</span>
      <span class="learn-spacer"></span>
      <span class="stamp">Fitted {{ fittedAt }}</span>
      <button class="btn btn-neutral" :disabled="busy" @click="refit">
        {{ busy ? 'Refitting…' : 'Refit now' }}
      </button>
    </div>

    <div v-if="showLearned && (error || item.last_error)" class="ev-error" style="margin-bottom:8px">
      ⚠ {{ error || item.last_error }}
    </div>

    <!-- ── battery: efficiency and self-consumption ── -->
    <template v-if="isEfficiency"><template v-if="showLearned">
      <div class="kpis" v-if="measured">
        <div class="card">
          <div class="k">Charging, measured at the battery</div>
          <div class="v">{{ measured.charge ? pct(measured.charge.efficiency) : '—' }}</div>
          <div class="savings-sub" v-if="measured.charge">
            and {{ fmt(measured.charge.loss_w, 0) }} W (± {{ fmt(measured.charge.loss_se_w, 0) }}) while charging
            · {{ fmt(measured.charge.hours, 1) }} h between {{ fmt(measured.charge.min_w, 0) }} and
            {{ fmt(measured.charge.max_w, 0) }} W{{ measured.charge.confident ? '' : ' · not enough yet' }}</div>
          <div class="savings-sub" v-else>no charging seen yet</div>
        </div>
        <div class="card">
          <div class="k">Discharging, measured at the battery</div>
          <div class="v">{{ measured.discharge ? pct(measured.discharge.efficiency) : '—' }}</div>
          <div class="savings-sub" v-if="measured.discharge">
            and {{ fmt(measured.discharge.loss_w, 0) }} W (± {{ fmt(measured.discharge.loss_se_w, 0) }}) while discharging
            · {{ fmt(measured.discharge.hours, 1) }} h between {{ fmt(measured.discharge.min_w, 0) }} and
            {{ fmt(measured.discharge.max_w, 0) }} W{{ measured.discharge.confident ? '' : ' · not enough yet' }}</div>
          <div class="savings-sub" v-else>no discharging seen yet</div>
        </div>
        <div class="card">
          <div class="k">Idle, measured at the battery</div>
          <div class="v">{{ measured.self_consumption_w != null ? fmt(measured.self_consumption_w, 0) + ' W' : '—' }}</div>
          <div class="savings-sub">leaving the battery while idle · {{ fmt(measured.idle_hours, 0) }} h seen
            · from the state of charge: {{ bal?.efficiency_given ? fmt(bal.self_consumption_w, 0) + ' W'
              + (bal.confident ? '' : ' (not yet well founded)') : '—' }}; the larger one is used</div>
        </div>
      </div>
      <div class="kpis">
        <div class="card" v-if="!bal?.efficiency_given">
          <div class="k">Efficiency, learned</div>
          <div class="v">{{ pct(bal?.efficiency) }}</div>
          <div class="savings-sub" v-if="bal">per direction · {{ pct(bal.round_trip) }} round trip
            · configured {{ pct(item.configured.round_trip) }}</div>
        </div>
        <div class="card" v-if="!bal?.efficiency_given">
          <div class="k">Conversion loss{{ bal?.conversion_loss_learned ? ', learned' : '' }}</div>
          <div class="v">{{ bal ? lossText(bal.charge_loss_w, bal.discharge_loss_w) : '—' }}</div>
          <div class="savings-sub" v-if="bal?.conversion_loss_learned">
            while charging or discharging · configured
            {{ lossText(item.configured.charge_loss_w, item.configured.discharge_loss_w) }}</div>
          <div class="savings-sub" v-else>
            configured value (charging / discharging): the history does not tell it apart from the efficiency{{
              bal?.conversion_loss_se_w != null ? ` (± ${fmt(bal.conversion_loss_se_w, 0)} W)` : '' }}</div>
        </div>
        <div class="card" v-if="!bal?.efficiency_given">
          <div class="k">Self-consumption, learned</div>
          <div class="v">{{ bal ? fmt(bal.self_consumption_w, 0) + ' W' : '—' }}</div>
          <div class="savings-sub">configured {{ fmt(item.configured.self_consumption_w ?? 0, 0) }} W</div>
        </div>
        <div class="card" v-if="bal?.efficiency_given && item.soc_check">
          <div class="k">From the state of charge alone</div>
          <div class="v">{{ pct(item.soc_check.efficiency) }}</div>
          <div class="savings-sub">per direction, with
            {{ lossText(item.soc_check.charge_loss_w, item.soc_check.discharge_loss_w) }} while converting and
            {{ fmt(item.soc_check.self_consumption_w, 0) }} W always: what the energy balance would say without the
            measurement, for comparison</div>
        </div>
        <div class="card">
          <div class="k">Plan uses</div>
          <div class="v">{{ pct(item.planned.charge_efficiency) }}</div>
          <div class="savings-sub">
            {{ pct(item.planned.charge_efficiency, 1) }} charge · {{ pct(item.planned.discharge_efficiency, 1) }} discharge
            · {{ lossText(item.planned.charge_loss_w, item.planned.discharge_loss_w) }} while converting
            · {{ fmt(item.planned.self_consumption_w ?? 0, 0) }} W always · {{ item.status === 'learned' ? 'learned' : 'configured' }}
          </div>
        </div>
      </div>

      <div class="subpanel">
        <h3>State of charge and power</h3>
        <PlotlyChart :traces="socTraces" :layout="socLayout" height="320px" />
        <div class="footnote">Shaded: the rest-to-rest windows the values are learned from.</div>
      </div>

      <details class="learn-details">
        <summary>How it is learned</summary>
        <div class="kpis" v-if="bal">
          <div class="card">
            <div class="k">Windows</div>
            <div class="v">{{ bal.windows }}</div>
            <div class="savings-sub">
              {{ bal.soc_windows ?? bal.windows }} rest to rest<span v-if="bal.energy_windows"> · {{ bal.energy_windows }} of a month (power only)</span>
              · over {{ fmt(bal.days) }} days · {{ bal.confident ? 'confident' : 'collecting' }}
            </div>
          </div>
          <div class="card">
            <div class="k">Charged in them</div>
            <div class="v">{{ fmt(bal.energy_in_kwh) }} kWh</div>
            <div class="savings-sub">needs {{ fmt(item.capacity_kwh * 1.5) }} kWh</div>
          </div>
          <div class="card">
            <div class="k">Unexplained</div>
            <div class="v">± {{ fmt(bal.rms_error_kwh, 2) }} kWh</div>
            <div class="savings-sub">per window · at most {{ fmt(item.capacity_kwh * 0.03, 2) }} kWh</div>
          </div>
        </div>
        <div class="subpanel">
          <h3>Windows ({{ windowsNewestFirst.length }})</h3>
          <div class="learn-scroll">
            <table>
              <thead><tr><th>From</th><th>To</th><th>Hours</th><th>In</th><th>Out</th><th>Converting (h)</th><th>Stored Δ</th><th>Unexplained</th></tr></thead>
              <tbody>
                <tr v-for="w in windowsNewestFirst" :key="w.start">
                  <td>{{ fmtDateTime(w.start) }}</td>
                  <td>{{ fmtDateTime(w.end) }}</td>
                  <td>{{ fmt(w.hours, 1) }}</td>
                  <td>{{ fmt(w.energy_in_kwh, 2) }}</td>
                  <td>{{ fmt(w.energy_out_kwh, 2) }}</td>
                  <td>{{ w.charge_hours == null || w.discharge_hours == null
                    ? '—' : fmt(w.charge_hours + w.discharge_hours, 1) }}</td>
                  <td>{{ w.soc_known === false ? '—' : fmt(w.delta_stored_kwh, 2) }}</td>
                  <td>{{ w.resid == null ? '—' : fmt(w.resid, 2) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="footnote" v-if="!windowsNewestFirst.length">
            No window yet: the battery has to rest (idle for 10 minutes) and rest again at least 12 hours later.
          </div>
        </div>
        <div class="footnote">
          A window runs from the battery resting to resting again at least 12 hours later. The energy charged
          and discharged in it (measured) must explain the change of the stored energy (from the two SoC
          readings): η × in − out ÷ η − self-consumption × hours, with the conversion loss taken off the energy
          for every hour the battery charged or discharged. Power history without SoC (imported from
          Home Assistant) counts in windows of a month: the change of the stored energy is unknown there, but
          it cannot exceed the capacity, small against a month's throughput. A weighted least-squares fit finds
          the efficiency η (per direction) and the self-consumption. The conversion loss (a fixed loss while
          charging or discharging) is learned too when the windows differ enough in power for it to be told apart
          from the efficiency (to ± 10 W), from the windows whose hours of converting are known (5-minute history);
          otherwise the configured values are used. A battery that reports its power at the battery (next to the
          power at its AC connection) has efficiency and conversion loss measured directly, per direction, from every
          reading; the windows then only give the self-consumption the state of charge shows beyond that, and the
          larger of it and the power leaving the battery while idle is used. A battery whose SoC windows do not fit is
          learned from its month windows alone. Windows with an unexplained SoC jump (BMS re-calibration) are
          dropped, except from full to full. Power up to {{ fmt(item.standby_w, 0) }} W while charging is the
          battery's standby and left out. With <code>efficiency: learned</code> on the battery, the plan and the
          savings accounting use the learned values once 6 windows have charged 1.5 × the capacity and the model
          explains them within their uncertainty.
        </div>
      </details>
    </template></template>

    <!-- ── heating and cooling: drift and running rates ── -->
    <template v-else-if="isThermal"><template v-if="showLearned">
      <div class="subpanel">
        <h3>Measured and model</h3>
        <PlotlyChart v-if="thermalTraces.length" :traces="thermalTraces" :layout="thermalLayout" height="340px" />
        <p v-else class="panel-hint">No measurements to compare the model with yet.</p>
        <div class="footnote">
          Shaded: share of each 15 minutes the device ran. Dashed lines: thresholds
          {{ item.bottom_threshold }}–{{ item.top_threshold }} {{ tUnit }}.
        </div>
      </div>

      <div class="kpis">
        <div class="card">
          <div class="k">Idle (drift){{ relax ? ` at ${fmt(item.rates.reference_value, 2)} ${tUnit}` : '' }}</div>
          <div class="v">{{ rate(item.rates.drift_per_h) }}</div>
          <div class="savings-sub">configured {{ rate(item.configured.drift_per_h) }}</div>
        </div>
        <template v-if="relax">
          <div class="card" data-testid="thermal-equilibrium">
            <div class="k">Drifts towards</div>
            <div class="v">{{ fmt(relax.equilibrium) }} {{ tUnit }}</div>
            <div class="savings-sub">
              <template v-for="(p, i) in relax.at.filter((_, k) => k !== 1)" :key="p.value">{{ i ? ' · ' : '' }}{{ rate(p.drift_per_h) }} at {{ fmt(p.value, 2) }} {{ tUnit }}</template></div>
          </div>
          <div class="card" data-testid="thermal-relax-rate">
            <div class="k">Relaxation rate</div>
            <div class="v">{{ fmt(relax.rate * 100, 1) }} %/h</div>
            <div class="savings-sub">of the gap to {{ fmt(relax.equilibrium) }} {{ tUnit }}<template
              v-if="relax.hours != null"> · time constant {{ fmt(relax.hours, 0) }} h</template></div>
          </div>
        </template>
        <div class="card" v-for="m in thermalModes" :key="m">
          <div class="k">{{ modeName(m) }} (net)</div>
          <div class="v">{{ rate(item.rates.running_per_h[m]) }}</div>
          <div class="savings-sub" v-if="item.configured.running_per_h[m] != null">
            configured {{ rate(item.configured.running_per_h[m]) }}</div>
        </div>
        <template v-if="startLoss">
          <div class="card" v-for="[m, l] in startLossModes" :key="'loss-' + m" data-testid="thermal-start-loss">
            <div class="k">Start-up loss{{ startLossModes.length > 1 ? ' · ' + modeName(m) : '' }}</div>
            <div class="v">{{ fmt(l.minutes, 1) }} min of running</div>
            <div class="savings-sub">
              {{ fmt(l.kwh * 1000, 0) }} Wh per start · from {{ l.starts }} starts</div>
          </div>
          <div class="card" v-if="!startLoss.learned" data-testid="thermal-start-loss">
            <div class="k">Start-up loss</div>
            <div class="v">Not learned yet</div>
            <div class="savings-sub" v-if="startLoss.reason">{{ startLoss.reason }}</div>
          </div>
        </template>
        <div class="card">
          <div class="k">Typical error</div>
          <template v-if="model.horizon_error != null">
            <div class="v" data-testid="thermal-error">± {{ fmt(model.horizon_error, 2) }} {{ tUnit }}</div>
            <div class="savings-sub">predicting {{ fmt(model.horizon_h, 0) }} h ahead</div>
          </template>
          <template v-else>
            <div class="v">{{ model.rmse == null ? '—' : fmt(model.rmse, 3) + ' ' + tUnit + '/h' }}</div>
            <div class="savings-sub">of the rate in one 15-min step (mostly the sensor's resolution)</div>
          </template>
        </div>
      </div>

      <details class="learn-details">
        <summary>How the model works</summary>
        <div class="kpis">
          <div class="card learn-wide">
            <div class="k">Form</div>
            <div class="v learn-formula">{{ thermalForm }}</div>
          </div>
          <div class="card">
            <div class="k">Windows used</div>
            <div class="v">{{ model.windows || '—' }}</div>
            <div class="savings-sub" v-if="model.windows">
              {{ model.off_windows }} idle · {{ Object.values(model.on_windows ?? {}).reduce((a, b) => a + b, 0) }} running · {{ model.outliers }} outliers</div>
          </div>
        </div>
        <div class="footnote">
          The model line in the chart runs on its own from the measured value, restarted every 6 hours, so it
          shows how far the learned rates drift from reality.
          Learned from <code>{{ item.entities.value }}</code>
          and <code>{{ Object.values(item.entities.modes).join(', ') }}</code>
          <template v-if="item.entities.ambient"> with ambient <code>{{ item.entities.ambient }}</code></template>.
          The planner uses these rates; until a model is learned it uses the configured ones.
          <template v-if="relax">
            While off, the value drifts the faster the farther it is from {{ fmt(relax.equilibrium) }} {{ tUnit }},
            so holding it at the edge of its band takes more running than in the middle. The planner counts
            that, so it pre-cools or pre-heats only as far as the price difference pays for, and the savings'
            thermostat drifts the same way.
          </template>
          <template v-if="startLoss?.learned">
            Start-up loss: after a start the device needs a while before it acts
            <template v-for="[m, l] in startLossModes" :key="'dead-' + m">
              ({{ startLossModes.length > 1 ? modeName(m).toLowerCase() + ': ' : '' }}{{ fmt(l.dead_time_min, 0) }} min),
              and it acts on for {{ fmt(l.coast_min, 0) }} min after a stop;
            </template>
            the difference is the running time each start loses. The planner counts it on every start, so it only
            makes a short run when the price difference pays for it, and the savings' thermostat pays it too.
            A switch-on under a minute is no start.
          </template>
        </div>
      </details>
    </template></template>

    <!-- ── car: driving habits ── -->
    <template v-else-if="isHabits"><template v-if="showLearned">
      <div class="kpis">
        <div class="card">
          <div class="k">Days learned</div>
          <div class="v">{{ model?.days ?? 0 }}</div>
          <div class="savings-sub">
            {{ model?.confident ? 'enough to plan with' : `${item.min_days} needed to plan with` }}<template
              v-if="model?.outliers"> · {{ model.outliers }} long {{ model.outliers === 1 ? 'trip' : 'trips' }} left out</template></div>
        </div>
        <div class="card">
          <div class="k">Predictable to</div>
          <div class="v">{{ model?.mae_kwh == null ? '—' : '± ' + fmt(model.mae_kwh) + ' kWh' }}</div>
          <div class="savings-sub">per day, against the other days of its weekday</div>
        </div>
        <div class="card" v-if="item.plug_examples?.length">
          <div class="k">Plugged in at night</div>
          <div class="savings-sub" style="margin-top:4px">on a workday, coming home with</div>
          <div v-for="e in item.plug_examples" :key="e.soc_pct" style="white-space:nowrap">
            {{ e.soc_pct }} % → <b>{{ share(e.probability) }}</b>
          </div>
          <div class="savings-sub" v-if="!model?.plug_slope">not enough evenings yet to tell by the charge level</div>
        </div>
        <div class="card" v-if="model?.kwh_per_km != null">
          <div class="k">Energy per 100 km</div>
          <div class="v">{{ fmt(model.kwh_per_km * 100) }} kWh</div>
          <div class="savings-sub">from the SoC and the odometer<template
            v-if="model.odometer_days"> · {{ model.odometer_days }} {{ model.odometer_days === 1 ? 'day' : 'days' }} from the odometer alone</template></div>
        </div>
      </div>

      <div class="subpanel">
        <h3>By weekday</h3>
        <div class="table-scroll"><table data-testid="habits-weekdays">
          <thead><tr>
            <th>Day</th><th>Typical</th><th>Busier (P80)</th><th>P95</th>
            <th>Leaves</th><th>Back</th><th>Plugged in at night</th>
          </tr></thead>
          <tbody>
            <tr v-for="r in habitRows" :key="r.name">
              <td>{{ r.name }}<span v-if="r.pooled" title="Too few days of its own: learned from all days of its kind">*</span></td>
              <td>{{ fmt(r.p50_kwh) }} kWh</td>
              <td>{{ fmt(r.p80_kwh) }} kWh</td>
              <td>{{ fmt(r.p95_kwh) }} kWh</td>
              <td><BorrowedValue :text="r.departure ?? '—'" :from="from(r, 'departure')" :weekday="r.wd" /></td>
              <td><BorrowedValue :text="r.arrival ?? '—'" :from="from(r, 'arrival')" :weekday="r.wd" /></td>
              <td><BorrowedValue :text="share(r.plug_in_share)" :from="from(r, 'plug_in_share')" :weekday="r.wd" /></td>
            </tr>
          </tbody>
        </table></div>
        <div class="footnote">
          Energy the car's battery used per day. * Too few days of its own yet: learned from all
          weekdays (Monday to Friday) or the weekend. Leaves and back are the typical (median) times, shown
          when the car was seen leaving on at least half of those days, or on three of them while it drives on most.
          <template v-if="weekdayBorrowed">
            Times and shares marked ↑
            are borrowed: too few of these days showed them while the car drives on most of them, so they
            come from all days Monday to Friday, or the weekend (hover for where from).
          </template>
        </div>
      </div>

      <div v-if="dayTypeRows.length" class="subpanel">
        <h3>By day type</h3>
        <div class="table-scroll"><table data-testid="habits-day-types">
          <thead><tr>
            <th>Day type</th><th>Weekday</th><th>Days</th><th>Typical</th><th>Busier (P80)</th>
            <th>Leaves</th><th>Back</th><th>Plugged in at night</th>
          </tr></thead>
          <tbody>
            <tr v-for="r in dayTypeRows" :key="r.key">
              <td>{{ r.type }}</td>
              <td>{{ r.weekday }}</td>
              <td>{{ r.days ?? '—' }}<span v-if="r.few_days" style="color:var(--muted-foreground);cursor:help"
                  title="Few days of this type: learned from them with a wide energy spread"> few</span></td>
              <template v-if="r.note"><td colspan="5" style="color:var(--muted-foreground)">{{ r.note }}</td></template>
              <template v-else>
                <td>{{ fmt(r.p50_kwh) }} kWh</td>
                <td>{{ fmt(r.p80_kwh) }} kWh</td>
                <td><BorrowedValue :text="r.departure ?? '—'" :from="from(r, 'departure')" :weekday="r.wd" /></td>
                <td><BorrowedValue :text="r.arrival ?? '—'" :from="from(r, 'arrival')" :weekday="r.wd" /></td>
                <td><BorrowedValue :text="share(r.plug_in_share)" :from="from(r, 'plug_in_share')" :weekday="r.wd" /></td>
              </template>
            </tr>
          </tbody>
        </table></div>
        <div class="footnote">
          Learned from the days of each type (Calendar). A day uses its type on its weekday when that
          has at least three days, else its type over all weekdays, else the weekday model above;
          a public holiday or day off without learned days has no trip. A type with only two days
          ("few") is learned from them with a wide spread: its busiest day as P80. Days away or on a
          journey are not learned from.
          <template v-if="typeBorrowed">
            Times and shares marked ↑
            are borrowed: the car drives on most of these days but too few of them showed the time, so
            it comes from the next wider level (the type over all weekdays, the weekday, all days of its
            kind; hover for which).
          </template>
        </div>
      </div>

      <div class="subpanel">
        <h3>Energy used per day</h3>
        <PlotlyChart v-if="habitTraces.length" :traces="habitTraces" :layout="habitLayout" height="300px" />
        <p v-else class="panel-hint">No complete day of the car's SoC yet.</p>
      </div>

      <p class="section-note" data-testid="habits-plan-note">
        <template v-if="item.use_in_plan">
          <b>In the plan:</b> the plan follows the car over the next days, as far as it looks (at most
          {{ item.settings.lookahead_days }} days after the next target's day): every target of the week, and on
          each weekday with a usual departure and arrival a trip that uses the energy of {{ quantileText }}.
          The car charges where that is cheapest over all of them, also ahead of a target or for a day without
          one, and so that it comes home with {{ fmt(item.settings.reserve_soc_pct, 0) }} % left. The targets
          stay as you set them. While the car is away, the plan counts on it being plugged in at its usual
          arrival when that is at least {{ fmt(item.settings.plug_in_threshold_pct, 0) }} % likely, from the
          charge level it is expected to come home with.
          <template v-if="!model?.confident">It starts once {{ item.min_days }} days are learned.</template>
        </template>
        <template v-else>
          <b>Not used by the plan.</b> Turn on <i>Plan with the learned driving habits</i> in the
          <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: item.device_id } }">car's settings ›</RouterLink>
          to plan every target of the week and the trips in between together.
        </template>
      </p>
    </template></template>

    <!-- ── battery or car: power by SoC ── -->
    <template v-else-if="isPowerCurve"><template v-if="showLearned">
      <div class="kpis">
        <div class="card" v-for="d in curveDirections" :key="d.direction">
          <div class="k">{{ curveName(d) }}</div>
          <div class="v">{{ curveValue(d) }}</div>
          <div class="savings-sub" :data-testid="'power-curve-sub-' + d.direction">{{ curveSub(d) }}</div>
        </div>
      </div>

      <div class="subpanel" v-for="d in curveDirections" :key="'chart-' + d.direction"
        :data-testid="'power-curve-' + d.direction">
        <h3>{{ curveName(d) }} power by SoC</h3>
        <PlotlyChart :traces="curveTraces(d)" :layout="curveLayout" height="280px" />
        <div class="footnote" :data-testid="'power-curve-note-' + d.direction">
          <b>{{ curveWhere(d) }}</b>
          <template v-if="item.device_kind === 'vehicle'">
            The car's own power: learned from the minutes it took less than its full request (the most the
            charger is sent), the median of them per 5 % of SoC, once a step has
            {{ item.min_limited_minutes }} minutes. Minutes at a charger with a lower limit do not count.
            Near full, a lower power carries on to the steps above it. At a charger, the plan and the
            control use the lower of the charger's limit and this curve.
          </template>
          <template v-else>
            Learned from the minutes the battery gave clearly less than Nornwatt asked for: the median of them
            per 5 % of SoC, once a step has {{ item.min_limited_minutes }} minutes. Near full, a lower charging
            power carries on to the steps above it; near empty, a lower discharging power to the steps below.
          </template>
        </div>
      </div>

      <p class="section-note" data-testid="power-curve-plan-note">
        <template v-if="item.in_use">
          <b>In the plan:</b>
          <template v-if="item.device_kind === 'vehicle'">a top-off before a deadline takes as long as this
            curve says, and each slot charges at most what the car takes at the SoC it has by then. The charge
            curve's efficiency only applies below its first point.</template>
          <template v-else>the plan and the savings' uncontrolled house charge and discharge at most this
            power at each SoC.</template>
        </template>
        <template v-else>
          <b>Not used by the plan.</b> Set <i>{{ item.device_kind === 'vehicle' ? 'Charge power' : 'Power' }} used
          for planning</i> to <i>Learned power curve</i> in the
          <RouterLink class="section-link" :to="{ path: '/settings/devices', query: { device: item.device_id } }">{{ item.device_kind === 'vehicle' ? "car's" : "battery's" }} settings ›</RouterLink>
          <template v-if="item.status === 'no_model' || item.status === 'collecting'"> once it has learned {{ item.device_kind === 'vehicle' ? 'what the car takes' : 'how it slows down' }}.</template>
        </template>
      </p>
    </template></template>

    <!-- ── switched load: power while on, from its plug ── -->
    <template v-else-if="isOnPower"><template v-if="showLearned">
      <div class="kpis" data-testid="on-power">
        <div class="card">
          <div class="k">Learned power while on</div>
          <div class="v" data-testid="on-power-learned">{{ onPower.learned }}</div>
          <div class="savings-sub">{{ onPower.basis }}</div>
        </div>
        <div class="card">
          <div class="k">Configured</div>
          <div class="v">{{ onPower.configured }}</div>
          <div class="savings-sub">a starting value until enough on-time is measured</div>
        </div>
        <div class="card">
          <div class="k">Used by the plan</div>
          <div class="v" data-testid="on-power-used">{{ onPower.used }}</div>
          <div class="savings-sub">{{ onPower.usedSub }}</div>
        </div>
      </div>

      <div class="subpanel" v-if="(item.recent_runs ?? []).some(r => r.median_w != null)">
        <h3>Power while running, per run</h3>
        <PlotlyChart :traces="onPowerTraces" :layout="onPowerLayout" height="240px" />
      </div>

      <p class="section-note" data-testid="on-power-note">
        Learned from the history Home Assistant keeps of <code>{{ item.entities?.switch }}</code> and its power
        sensor <code>{{ (item.entities?.power ?? []).join(' − ') }}</code>: the typical draw while the switch is
        on, leaving out the first {{ item.settle_min }} minutes after each switch-on, the last minute before each
        switch-off, gaps and the minutes in which the load idles. It replaces the configured value once
        {{ item.min_on_hours }} hours in {{ item.min_runs }} runs are measured, in the plan, the savings, the
        control and the self-test. The live power always comes from the sensor.
      </p>
    </template></template>

    <!-- ── PV: learned from the measured production ── -->
    <template v-else-if="isPv">
      <div v-if="showForecast" class="row2">
        <div class="subpanel">
          <h3>Forecast for the next days</h3>
          <PlotlyChart :traces="pvForecastTraces"
            :layout="{ xaxis: { type: 'date', tickformat: '%H' }, yaxis: { title: 'kW', rangemode: 'tozero' },
                       yaxis2: { overlaying: 'y', side: 'right', range: [0, 100], showgrid: false, title: 'cloud %' },
                       legend: { orientation: 'h', y: -0.2 } }"
            height="260px" />
          <div v-if="item.intraday" class="footnote">
            Last hour: measured {{ fmt(item.intraday.measured_kw, 2) }} kW, model {{ fmt(item.intraday.model_kw, 2) }} kW.
            The coming hours are corrected by {{ item.intraday.delta_kw >= 0 ? '+' : '−' }}{{ fmt(Math.abs(item.intraday.delta_kw), 2) }} kW,
            fading within about three hours.
          </div>
        </div>
        <div class="subpanel">
          <h3>Forecast per day</h3>
          <table>
            <thead><tr><th>Day</th><th>Energy</th></tr></thead>
            <tbody>
              <tr v-for="d in forecastDays" :key="d.date">
                <td>{{ dayLabel(d.date) }}</td>
                <td>{{ fmt(d.kwh) }} kWh</td>
              </tr>
            </tbody>
          </table>
          <div class="footnote">The first and last day are only partly inside the planning horizon.</div>
        </div>
      </div>

      <template v-if="showLearned">
      <div class="subpanel">
        <div class="panel-head">
          <h3>Measured and model, per day</h3>
          <span class="learn-spacer"></span>
          <div class="range-btns">
            <button v-for="r in RANGES" :key="r.days"
              :class="['range-btn', rangeDays === r.days ? 'active' : '']"
              @click="rangeDays = r.days">{{ r.label }}</button>
          </div>
        </div>
        <PlotlyChart :traces="seriesTraces"
          :layout="{ xaxis: { type: 'date', tickformat: '%d.%m.%y' }, yaxis: { title: 'kWh/day', rangemode: 'tozero' } }"
          height="300px" />
        <div class="footnote">
          The model line is what the archived weather forecast of each day gave, without the correction by the
          last hour. Most of the difference is the weather forecast itself.
        </div>
      </div>

      <div v-if="model" class="subpanel">
        <h3>What it learned about the PV system</h3>
        <div class="kpis" style="margin-bottom:0">
          <div class="card">
            <div class="k">Orientation</div>
            <div class="v">{{ azimuthText(model.azimuth) }}</div>
          </div>
          <div class="card">
            <div class="k">Tilt</div>
            <div class="v">{{ fmt(model.tilt, 0) }}°</div>
          </div>
          <div class="card">
            <div class="k">Power at 1000 W/m²</div>
            <div class="v">{{ fmt(model.k * 1000, 1) }} kW</div>
          </div>
          <div class="card">
            <div class="k">Inverter limit</div>
            <div class="v">{{ fmt(model.cap_kw, 1) }} kW</div>
          </div>
          <div class="card">
            <div class="k">Typical error</div>
            <div class="v">{{ fmt(model.mae_kwh) }} kWh/day</div>
            <div class="savings-sub">of {{ fmt(model.mean_kwh) }} kWh/day, last 60 days</div>
          </div>
          <div class="card">
            <div class="k">Days used</div>
            <div class="v">{{ model.n_days }}</div>
          </div>
        </div>
      </div>

      <details class="learn-details">
        <summary>How the model works</summary>
        <div v-if="model" class="kpis">
          <div class="card">
            <div class="k">Shaded sun positions</div>
            <div class="v">{{ shadedBins }}</div>
          </div>
          <div class="card">
            <div class="k">With snow on the ground</div>
            <div class="v">{{ fmt(model.snow_factor * 100, 0) }} %</div>
            <div class="savings-sub">{{ model.n_snow_hours }} hours seen</div>
          </div>
          <div class="card">
            <div class="k">Snow or fog on the panels</div>
            <div class="v">{{ model.suspect_days.length }} days</div>
          </div>
        </div>
        <div class="footnote">
          Hour by hour, the measured production of <code>{{ item.history_entity }}</code> is compared with
          what Open-Meteo's forecast for that hour said (direct and diffuse irradiance). From that the model
          learns the orientation, tilt and power of the panels, the inverter limit, a shading factor per sun
          position (what the best clear hours reach there), how far the weather forecast is off per type of sky,
          and how much the panels deliver while snow lies. Hours with snow and days that were forecast clear but
          stayed dark on cold days (snow or fog on the panels) are left out of the training. The forecast applies
          this to Open-Meteo's current forecast and corrects the next hours by the deviation of the last hour.
          Refitted every {{ fmt(item.refit_interval_h, 0) }} h.
        </div>
      </details>
      </template>
    </template>

    <!-- ── consumption forecast ── -->
    <template v-else>
      <div v-if="showForecast" class="row2">
        <div class="subpanel">
          <h3>Forecast for the next days</h3>
          <PlotlyChart :traces="forecastTraces" :layout="forecastLayout" height="260px" />
          <div v-if="cycle?.used" class="footnote" data-testid="cycle-forecast-note">
            {{ cycle.on ? 'Running' : 'Paused' }} since {{ cycleSince }} ({{ cycle.minutes }} min),
            {{ cycleTimes }}. The shaded hours follow the learned run and pause lengths, fading into the daily
            forecast within {{ cycleModel?.fade_min }} min.
          </div>
        </div>
        <div class="subpanel">
          <h3>Forecast per day</h3>
          <table>
            <thead><tr><th>Day</th><th v-if="isTemp">Expected temp.</th><th>Energy</th></tr></thead>
            <tbody>
              <tr v-for="d in forecastDays" :key="d.date">
                <td>{{ dayLabel(d.date) }}
                  <span v-if="d.day_class_label" class="day-class-tag" data-testid="forecast-day-class"
                        :title="d.household_class !== d.day_class ? (item.day_types?.labels?.[d.household_class] ?? d.household_class) + ': this forecast does not use it, forecast as a regular day' : 'Forecast for this day class'">{{ d.day_class_label }}</span>
                </td>
                <td v-if="isTemp">{{ fmt(d.temp) }} °C</td>
                <td>{{ fmt(d.kwh) }} kWh</td>
              </tr>
            </tbody>
          </table>
          <div class="footnote">The first and last day are only partly inside the planning horizon.</div>
        </div>
      </div>

      <template v-if="showLearned">
      <div class="subpanel">
        <div class="panel-head">
          <h3>Measured and forecast, per day</h3>
          <span class="learn-spacer"></span>
          <div class="range-btns">
            <button v-for="r in RANGES" :key="r.days"
              :class="['range-btn', rangeDays === r.days ? 'active' : '']"
              @click="rangeDays = r.days">{{ r.label }}</button>
          </div>
        </div>
        <PlotlyChart :traces="seriesTraces"
          :layout="{ xaxis: { type: 'date', tickformat: '%d.%m.%y' }, yaxis: { title: 'kWh/day', rangemode: 'tozero' } }"
          height="300px" />
      </div>

      <div class="row2">
        <div class="subpanel">
          <h3>A typical day: share of the day's energy per hour</h3>
          <PlotlyChart :traces="shapeTraces"
            :layout="{ xaxis: { title: 'Local hour', dtick: 3 }, yaxis: { title: '% of daily energy', rangemode: 'tozero' } }"
            height="300px" />
        </div>
        <div v-if="model" class="subpanel">
          <h3>How accurate it is</h3>
          <div class="kpis" style="margin-bottom:0">
            <div class="card">
              <div class="k">Typical error</div>
              <div class="v">{{ fmt(model.mae_kwh) }} kWh/day</div>
            </div>
            <div class="card">
              <div class="k">Variance explained</div>
              <div class="v">{{ fmt(model.r2 * 100, 0) }} %</div>
            </div>
            <div class="card">
              <div class="k">Days used</div>
              <div class="v">{{ model.n_days }}</div>
            </div>
          </div>
        </div>
      </div>

      <DayClassesPanel v-if="item.day_types" :view="item.day_types" />

      <div v-if="cycleModel" class="subpanel">
        <h3>On/off cycle</h3>
        <div class="kpis" style="margin-bottom:0">
          <div class="card">
            <div class="k">Power while on</div>
            <div class="v">{{ fmt(cycleModel.on_kw, 2) }} kW</div>
            <div class="savings-sub">{{ fmt(cycleModel.off_kw, 2) }} kW while paused</div>
          </div>
          <div class="card">
            <div class="k">Cycles seen</div>
            <div class="v">{{ cycleModel.n_runs }}</div>
            <div class="savings-sub">{{ cycleModel.min_cycles }} needed · over {{ cycleModel.n_days }} days</div>
          </div>
          <div class="card">
            <div class="k">Spikes left out</div>
            <div class="v">{{ cycleModel.n_spikes }}</div>
            <div class="savings-sub">above {{ fmt(cycleModel.spike_kw, 1) }} kW, up to {{ cycleModel.spike_max_min }} min</div>
          </div>
          <div class="card">
            <div class="k">Short-term forecast</div>
            <div class="v">{{ cycle.used ? 'In use' : 'Not in use' }}</div>
            <div class="savings-sub">{{ cycle.used ? `${cycle.on ? 'running' : 'paused'} since ${cycleSince} (${cycle.minutes} min)` : cycle.reason }}</div>
            <div v-if="cycleTimes" class="savings-sub" data-testid="cycle-times">{{ cycleTimes }}</div>
          </div>
        </div>
        <table style="margin-top:12px">
          <thead><tr><th>Daily energy</th><th>Typical run</th><th>Typical pause</th></tr></thead>
          <tbody>
            <tr v-for="l in cycleModel.lengths" :key="l.kwh">
              <td>{{ fmt(l.kwh) }} kWh</td>
              <td>{{ l.run_min }} min</td>
              <td>{{ l.pause_min }} min</td>
            </tr>
          </tbody>
        </table>
        <div class="footnote">
          Learned from the device's own 5-minute history: when it runs, for how long, and how long it pauses,
          with longer or shorter runs on days of more or less energy. Short bursts well above the usual power
          (a defrost, hot water) are not counted as runs; they stay in the daily forecast. At each plan the
          device's current state (running or paused, and since when) gives the expected power of the next
          quarters of an hour, fading into the daily forecast over {{ cycleModel.fade_min }} min (one typical
          cycle). The daily energy does not change.
          <template v-if="!cycle.enabled">It is turned off in the forecast's settings.</template>
        </div>
      </div>

      <details class="learn-details">
        <summary>How the model works</summary>
        <div v-if="model" class="kpis">
          <div class="card learn-wide">
            <div class="k">Daily energy</div>
            <div class="v learn-formula">{{ formula }}</div>
          </div>
          <div class="card">
            <div class="k">Excluded / outliers</div>
            <div class="v">{{ counts.excluded }} / {{ counts.outlier }}</div>
          </div>
          <div class="card">
            <div class="k">Carry-forward</div>
            <div class="v">{{ fmt(model.rho * 100, 0) }} %</div>
          </div>
        </div>
        <div class="subpanel" v-if="isTemp">
          <h3>Daily energy against outdoor temperature</h3>
          <PlotlyChart :traces="scatterTraces"
            :layout="{ xaxis: { title: 'Daily mean outdoor temperature (°C)' }, yaxis: { title: 'kWh/day', rangemode: 'tozero' }, hovermode: 'closest' }"
            height="340px" />
        </div>
        <div class="footnote">
          The forecast line per day is the fitted curve for each day's measured temperature, without the
          carry-forward correction. Excluded and outlier days are not trained on, nor are days
          without a temperature reading.
          <template v-if="model?.last_day">
            The forecast includes {{ fmt(model.rho * 100, 0) }} % of the {{ fmt(model.last_residual) }} kWh
            model error on {{ model.last_day }}, fading day by day.
          </template>
          Trained on <template v-if="item.own_history">the hourly history Nornwatt keeps of this device (measured, and imported from Home Assistant where set up)</template><code v-else>{{ item.history_entity }}</code>
          <template v-if="item.subtract?.length"> minus
            <template v-for="(e, i) in item.subtract" :key="e"><code>{{ e }}</code><template v-if="i < item.subtract.length - 1">, </template></template>
            (consumers with their own forecast)</template>
          <template v-if="item.temperature_entity"> with <code>{{ item.temperature_entity }}</code></template>
          <template v-if="item.weather_entity">, forecast from <code>{{ item.weather_entity }}</code></template>.
        </div>
        <div class="subpanel" v-if="excludedDays.length">
          <h3>Days not trained on ({{ excludedDays.length }})</h3>
          <div class="learn-scroll">
            <table>
              <thead><tr><th>Day</th><th>Reason</th><th>Measured</th><th>Model</th><th v-if="isTemp">Temp.</th></tr></thead>
              <tbody>
                <tr v-for="d in excludedDays" :key="d.date">
                  <td>{{ d.date }}</td>
                  <td>{{ d.status === 'excluded' ? 'Excluded by rule' : 'Outlier' }}</td>
                  <td>{{ fmt(d.kwh) }} kWh</td>
                  <td>{{ d.model_kwh == null ? '—' : fmt(d.model_kwh) + ' kWh' }}</td>
                  <td v-if="isTemp">{{ d.temp == null ? '—' : fmt(d.temp) + ' °C' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </details>
      </template>
    </template>
  </div>
</template>
