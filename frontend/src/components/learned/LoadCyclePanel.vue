<script setup lang="ts">
// The learned on/off cycle of a device that runs and pauses (a heat pump, a
// freezer), and whether the short-term forecast uses it now.
import { computed } from 'vue'
import { cycleTimesText } from '../../lib/cycle'
import { fmt, fmtTime } from '../../lib/format'
import type { LearnedCycle } from '../../lib/learned/types'

const props = defineProps<{ cycle: LearnedCycle }>()

const cycleModel = computed(() => props.cycle.model ?? null)
// When the current run or pause likely ends (and the next run starts).
const cycleTimes = computed(() => (props.cycle.used ? cycleTimesText(props.cycle) : ''))
</script>

<template>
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
        <div class="savings-sub">{{ cycle.used ? `${cycle.on ? 'running' : 'paused'} since ${fmtTime(cycle.since)} (${cycle.minutes} min)` : cycle.reason }}</div>
        <div v-if="cycleTimes" class="savings-sub" data-testid="cycle-times">{{ cycleTimes }}</div>
      </div>
    </div>
    <table style="margin-top:12px">
      <thead><tr><th>Daily energy</th><th>Typical run</th><th>Typical pause</th></tr></thead>
      <tbody>
        <tr v-for="l in cycleModel.lengths" :key="l.kwh">
          <td>{{ fmt(l.kwh, 1) }} kWh</td>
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
</template>
