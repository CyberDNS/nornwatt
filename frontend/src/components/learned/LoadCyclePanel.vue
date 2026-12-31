<script setup lang="ts">
// The learned on/off cycle of a device that runs and pauses (a heat pump, a
// freezer), and whether the short-term forecast uses it now.
import { computed } from 'vue'
import InfoHint from '../InfoHint.vue'
import { t } from '../../i18n'
import { cycleTimesText } from '../../lib/cycle'
import { backendText } from '../../i18n/backend'
import { fmt, fmtTime } from '../../lib/format'
import type { LearnedCycle } from '../../lib/learned/types'

const props = defineProps<{ cycle: LearnedCycle }>()

const cycleModel = computed(() => props.cycle.model ?? null)
// When the current run or pause likely ends (and the next run starts).
const cycleTimes = computed(() => (props.cycle.used ? cycleTimesText(props.cycle) : ''))
// Whether it runs or pauses now and since when; why the forecast does not use it.
const stateText = computed(() => {
  const c = props.cycle
  if (!c.used) return backendText(c.reason)
  const values = { since: fmtTime(c.since), minutes: c.minutes }
  return c.on ? t('learning.cycle.runningSince', values) : t('learning.cycle.pausedSince', values)
})
</script>

<template>
  <div v-if="cycleModel" class="subpanel">
    <h3>{{ $t('learning.cycle.title') }} <InfoHint>
      {{ $t('learning.cycle.footnote', { minutes: cycleModel.fade_min }) }}
      <template v-if="!cycle.enabled">{{ $t('learning.cycle.turnedOff') }}</template>
    </InfoHint></h3>
    <div class="kpis" style="margin-bottom:0">
      <div class="card">
        <div class="k">{{ $t('learning.cycle.powerOn') }}</div>
        <div class="v">{{ fmt(cycleModel.on_kw, 2) }} kW</div>
        <div class="savings-sub">{{ $t('learning.cycle.powerPaused', { power: fmt(cycleModel.off_kw, 2) }) }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.cycle.seen') }}</div>
        <div class="v">{{ cycleModel.n_runs }}</div>
        <div class="savings-sub">{{ $t('learning.cycle.seenSub', { needed: cycleModel.min_cycles, days: cycleModel.n_days }) }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.cycle.spikes') }}</div>
        <div class="v">{{ cycleModel.n_spikes }}</div>
        <div class="savings-sub">{{ $t('learning.cycle.spikesSub', { power: fmt(cycleModel.spike_kw, 1), minutes: cycleModel.spike_max_min }) }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.cycle.shortTerm') }}</div>
        <div class="v">{{ cycle.used ? $t('learning.cycle.inUse') : $t('learning.cycle.notInUse') }}</div>
        <div class="savings-sub">{{ stateText }}</div>
        <div v-if="cycleTimes" class="savings-sub" data-testid="cycle-times">{{ cycleTimes }}</div>
      </div>
    </div>
    <div class="table-scroll" style="margin-top:12px"><table>
      <thead><tr><th>{{ $t('learning.cycle.dailyEnergy') }}</th><th>{{ $t('learning.cycle.typicalRun') }}</th><th>{{ $t('learning.cycle.typicalPause') }}</th></tr></thead>
      <tbody>
        <tr v-for="l in cycleModel.lengths" :key="l.kwh">
          <td>{{ fmt(l.kwh, 1) }} kWh</td>
          <td>{{ $t('common.duration.minutes', { n: l.run_min }) }}</td>
          <td>{{ $t('common.duration.minutes', { n: l.pause_min }) }}</td>
        </tr>
      </tbody>
    </table></div>
  </div>
</template>
