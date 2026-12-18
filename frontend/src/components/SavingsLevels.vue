<script setup lang="ts">
import type { Levels } from '../lib/savings/levels'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { fetchSavingsLevels } from '../api.js'
import { isDark } from '../composables/useTheme'
import { series, withAlpha } from '../lib/chartTheme'
import { fmtEur } from '../lib/format'
import { plotTime } from '../lib/plotTime'
import { eurTickFormat } from '../lib/savings'
import { hoverText, splitSigns, startNote, STEP_COLOUR, spanWords } from '../lib/savings/levels'
import InfoHint from './InfoHint.vue'
import PlotlyChart from './PlotlyChart.js'
import RangeButtons from './RangeButtons.vue'

// What each built-in level brought: per step between neighbouring levels
// (PV, Battery, Night timer, Smart wallbox, Nornwatt) its settled saving
// since the start of the window, stacked; the steps add up to the saving
// against "No PV/battery", drawn as the total line.  A step below zero is
// stacked below zero, apart from the others.  All figures come from the
// server (/api/savings/levels); the built-in levels only, whatever profile
// is chosen.

interface Range { label: string, days: number }
const RANGES: Range[] = [
  { label: 'Today', days: 1 }, { label: '3 d', days: 3 }, { label: '7 d', days: 7 },
  { label: '30 d', days: 30 }, { label: '90 d', days: 90 }, { label: '1 y', days: 365 },
]
const range = ref<Range>(RANGES[2])
const pending = ref<Range | null>(null)
const data = ref<Levels | null>(null)
const loaded = ref(false)
let request = 0
let timer: ReturnType<typeof setInterval> | undefined

async function load(r: Range = range.value) {
  const mine = ++request
  pending.value = r
  try {
    const resp = await fetchSavingsLevels(r.days) as Levels
    if (mine !== request) return
    data.value = resp
    range.value = r
  } catch {
    /* keep what is shown */
  }
  if (mine === request) pending.value = null
  loaded.value = true
}
onMounted(() => { load(); timer = setInterval(() => load(), 5 * 60_000) })
onUnmounted(() => clearInterval(timer))

const filled = computed(() => (data.value?.t.length ?? 0) > 0)
const note = computed(() => startNote(data.value))
const colourOf = (id: string) => series()[STEP_COLOUR[id] ?? 'neutral']

const traces = computed(() => {
  const d = data.value
  if (!d || !filled.value) return []
  const out: Record<string, unknown>[] = []
  const total = d.total.saved
  const x = d.t.map(plotTime)
  // Positive parts stack upwards, negative parts downwards, each step in its colour.
  for (const [group, part] of [['up', 'up'], ['down', 'down']] as const) {
    for (const s of d.steps) {
      const ys = splitSigns(s.saved)[part]
      if (!ys.some(v => v !== 0)) continue
      out.push({ type: 'scatter', mode: 'lines', name: s.label, x, y: ys, stackgroup: group,
                 line: { width: 0.5, color: colourOf(s.id) }, fillcolor: withAlpha(colourOf(s.id), 0.55),
                 hoverinfo: 'skip' })
    }
  }
  out.push({ type: 'scatter', mode: 'lines', name: 'Total', x, y: total,
             line: { color: isDark.value ? '#e8eaf0' : '#1a1f2b', width: 2 },
             hovertext: total.map((_, k) => hoverText(d.steps, total, k)), hovertemplate: '%{hovertext}<extra></extra>' })
  return out
})

const layout = computed(() => {
  const d = data.value
  if (!d) return {}
  const c = series()
  const all = [...d.total.saved, ...d.steps.flatMap(s => s.saved)]
  return {
    height: 280,
    margin: { t: 8, r: 18, b: 48, l: 52 },
    hovermode: 'x',
    hoverlabel: {
      bgcolor: isDark.value ? '#1f2430' : '#ffffff', bordercolor: isDark.value ? '#4a5266' : '#c3c8d6',
      font: { size: 12, color: isDark.value ? '#e8eaf0' : '#1a1f2b' }, align: 'left',
    },
    showlegend: false,
    xaxis: {
      type: 'date', tickangle: 0, showspikes: true, spikemode: 'across', spikesnap: 'cursor',
      spikethickness: 1, spikedash: 'solid', spikecolor: c.neutral,
      tickformatstops: [
        { dtickrange: [null, 86_400_000], value: '%H:%M<br>%a %d.%m.' },
        { dtickrange: [86_400_000, null], value: '%a<br>%d.%m.' },
      ],
    },
    yaxis: { title: { text: '€', standoff: 4 }, tickformat: eurTickFormat(all), zeroline: true, nticks: 5 },
  }
})

/** The legend under the chart: each step with its figure at the end of the
 *  window and the money still open for it, top step first. */
const legend = computed(() => {
  const d = data.value
  if (!d) return []
  return [...d.steps].reverse().map(s => ({ ...s, colour: colourOf(s.id), help: spanWords(s) }))
})
const active = computed(() => pending.value ?? range.value)
</script>

<template>
  <div class="savings-levels" data-testid="savings-levels">
    <RangeButtons :ranges="RANGES" :active="active" @pick="(r: Range) => load(r)" />
    <p v-if="note" class="panel-hint" style="margin:6px 0 0" data-testid="savings-levels-note">{{ note }}</p>
    <template v-if="data && filled">
      <div class="savings-levels-chart" data-testid="savings-levels-chart">
        <PlotlyChart :traces="traces" :layout="layout" height="280px" />
      </div>
      <table class="levels-table" data-testid="savings-levels-table">
        <thead>
          <tr><th /><th>Saved</th><th>Still open</th></tr>
        </thead>
        <tbody>
          <tr v-for="s in legend" :key="s.id" :data-testid="`savings-level-${s.id}`">
            <td>
              <span class="swatch" :style="{ background: s.colour }" />{{ s.label }}
              <InfoHint :label="`About ${s.label}`">{{ s.help }}</InfoHint>
            </td>
            <td :class="(s.final ?? 0) < 0 ? 'bad' : ''">{{ fmtEur(s.final ?? 0, true) }}</td>
            <td class="muted">{{ fmtEur(s.open ?? 0, true) }}</td>
          </tr>
          <tr class="total-row" data-testid="savings-level-total">
            <td>Total, against "{{ data.total.against }}"</td>
            <td>{{ fmtEur(data.total.final ?? 0, true) }}</td>
            <td class="muted">{{ fmtEur(data.total.open ?? 0, true) }}</td>
          </tr>
        </tbody>
      </table>
    </template>
    <p v-else-if="loaded && !note" class="panel-hint">No savings recorded yet.</p>
  </div>
</template>

<style scoped>
.savings-levels-chart { margin-top: 8px; }
.levels-table { width: 100%; border-collapse: collapse; font-size: .82rem; margin-top: 4px; }
.levels-table th { font-weight: 500; font-size: .76rem; color: var(--muted-foreground); text-align: right; padding: 2px 4px; }
.levels-table td { padding: 3px 4px; border-top: 1px solid var(--border); font-variant-numeric: tabular-nums; }
.levels-table td + td { text-align: right; white-space: nowrap; }
.levels-table .muted { color: var(--muted-foreground); }
.total-row td { font-weight: 600; }
.swatch { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px; vertical-align: -1px; }
</style>
