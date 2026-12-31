<script setup lang="ts">
import DetailsFold from '../DetailsFold.vue'
import InfoHint from '../InfoHint.vue'
// A battery's efficiency and self-consumption, learned from its energy
// balance (and measured at the battery where it reports that).
import { computed } from 'vue'
import { t } from '../../i18n'
import PlotlyChart from '../PlotlyChart'
import { fmt, fmtDateTime, fmtPct } from '../../lib/format'
import { fitColours } from '../../lib/learned/colours'
import { socLayout, socTraces, windowRows } from '../../lib/learned/efficiencyChart'
import type { LearnedEfficiency } from '../../lib/learned/types'

const props = defineProps<{ item: LearnedEfficiency }>()

const bal = computed(() => props.item.balance ?? null)
// Battery-side power: the inverter measured directly (core/battery_conversion).
const measured = computed(() => props.item.measured ?? null)
/** The conversion loss while charging and discharging: one figure when they are the same. */
const lossText = (c: number | null | undefined, d: number | null | undefined) =>
  (c === d ? `${fmt(c ?? 0, 0)} W` : `${fmt(c ?? 0, 0)} / ${fmt(d ?? 0, 0)} W`)
// Each window with what the fitted model leaves unexplained (kWh).
const windowsNewestFirst = computed(() => windowRows(props.item.windows ?? [], bal.value, props.item.measured))
/** The self-consumption the state of charge shows, next to the one measured while idle. */
const socSelfConsumption = computed(() => {
  const b = bal.value
  if (!b?.efficiency_given) return '—'
  const power = fmt(b.self_consumption_w, 0)
  return b.confident ? t('learning.efficiency.watts', { power }) : t('learning.efficiency.notFounded', { power })
})
/** A direction measured at the battery: its conversion loss and what it was seen over. */
const measuredSub = (charge: boolean) => {
  const m = charge ? measured.value?.charge : measured.value?.discharge
  if (!m) return ''
  const values = {
    loss: fmt(m.loss_w, 0), se: fmt(m.loss_se_w, 0), hours: fmt(m.hours, 1), min: fmt(m.min_w, 0), max: fmt(m.max_w, 0),
  }
  if (charge) return m.confident ? t('learning.efficiency.measuredCharge', values) : t('learning.efficiency.measuredChargeUnsure', values)
  return m.confident ? t('learning.efficiency.measuredDischarge', values) : t('learning.efficiency.measuredDischargeUnsure', values)
}
// The battery's setting that plans with the learned values, as it is written in the configuration.
const LEARNED_SETTING = 'efficiency: learned'
const socChartTraces = computed(() => socTraces(props.item.series ?? [], fitColours()))
const socChartLayout = computed(() => socLayout(props.item.series ?? [], props.item.windows ?? [], fitColours()))
</script>

<template>
  <div class="kpis" v-if="measured">
    <div class="card">
      <div class="k">{{ $t('learning.efficiency.chargeMeasured') }}</div>
      <div class="v">{{ measured.charge ? fmtPct(measured.charge.efficiency) : '—' }}</div>
      <div class="savings-sub" v-if="measured.charge">{{ measuredSub(true) }}</div>
      <div class="savings-sub" v-else>{{ $t('learning.efficiency.noCharging') }}</div>
    </div>
    <div class="card">
      <div class="k">{{ $t('learning.efficiency.dischargeMeasured') }}</div>
      <div class="v">{{ measured.discharge ? fmtPct(measured.discharge.efficiency) : '—' }}</div>
      <div class="savings-sub" v-if="measured.discharge">{{ measuredSub(false) }}</div>
      <div class="savings-sub" v-else>{{ $t('learning.efficiency.noDischarging') }}</div>
    </div>
    <div class="card">
      <div class="k">{{ $t('learning.efficiency.idleMeasured') }}</div>
      <div class="v">{{ measured.self_consumption_w != null ? fmt(measured.self_consumption_w, 0) + ' W' : '—' }}</div>
      <div class="savings-sub">{{ $t('learning.efficiency.idleSub', { hours: fmt(measured.idle_hours, 0), soc: socSelfConsumption }) }}</div>
    </div>
  </div>
  <div class="kpis">
    <div class="card" v-if="!bal?.efficiency_given">
      <div class="k">{{ $t('learning.efficiency.efficiencyLearned') }}</div>
      <div class="v">{{ fmtPct(bal?.efficiency) }}</div>
      <div class="savings-sub" v-if="bal">{{ $t('learning.efficiency.efficiencySub', { roundTrip: fmtPct(bal.round_trip), configured: fmtPct(item.configured.round_trip) }) }}</div>
    </div>
    <div class="card" v-if="!bal?.efficiency_given">
      <div class="k">{{ bal?.conversion_loss_learned ? $t('learning.efficiency.lossLearned') : $t('learning.efficiency.loss') }}</div>
      <div class="v">{{ bal ? lossText(bal.charge_loss_w, bal.discharge_loss_w) : '—' }}</div>
      <div class="savings-sub" v-if="bal?.conversion_loss_learned">
        {{ $t('learning.efficiency.lossLearnedSub', { configured: lossText(item.configured.charge_loss_w, item.configured.discharge_loss_w) }) }}</div>
      <div class="savings-sub" v-else>
        {{ bal?.conversion_loss_se_w != null
          ? $t('learning.efficiency.lossConfiguredSe', { se: fmt(bal.conversion_loss_se_w, 0) })
          : $t('learning.efficiency.lossConfigured') }}</div>
    </div>
    <div class="card" v-if="!bal?.efficiency_given">
      <div class="k">{{ $t('learning.efficiency.selfLearned') }}</div>
      <div class="v">{{ bal ? fmt(bal.self_consumption_w, 0) + ' W' : '—' }}</div>
      <div class="savings-sub">{{ $t('learning.efficiency.configuredWatts', { power: fmt(item.configured.self_consumption_w ?? 0, 0) }) }}</div>
    </div>
    <div class="card" v-if="bal?.efficiency_given && item.soc_check">
      <div class="k">{{ $t('learning.efficiency.socAlone') }}</div>
      <div class="v">{{ fmtPct(item.soc_check.efficiency) }}</div>
      <div class="savings-sub">{{ $t('learning.efficiency.socAloneSub', {
        loss: lossText(item.soc_check.charge_loss_w, item.soc_check.discharge_loss_w), power: fmt(item.soc_check.self_consumption_w, 0),
      }) }}</div>
    </div>
    <div class="card">
      <div class="k">{{ $t('learning.efficiency.planUses') }}</div>
      <div class="v">{{ fmtPct(item.planned.charge_efficiency) }}</div>
      <div class="savings-sub">
        {{ $t('learning.efficiency.planUsesSub', {
          charge: fmtPct(item.planned.charge_efficiency, 1), discharge: fmtPct(item.planned.discharge_efficiency, 1),
          loss: lossText(item.planned.charge_loss_w, item.planned.discharge_loss_w), power: fmt(item.planned.self_consumption_w ?? 0, 0),
          source: item.status === 'learned' ? $t('learning.efficiency.sourceLearned') : $t('learning.efficiency.sourceConfigured'),
        }) }}
      </div>
    </div>
  </div>

  <div class="subpanel">
    <h3>{{ $t('learning.efficiency.chartTitle') }} <InfoHint>{{ $t('learning.efficiency.chartFootnote') }}</InfoHint></h3>
    <PlotlyChart :traces="socChartTraces" :layout="socChartLayout" height="320px" />
  </div>

  <DetailsFold id="learning.efficiency">
    <div class="kpis" v-if="bal">
      <div class="card">
        <div class="k">{{ $t('learning.efficiency.windows') }}</div>
        <div class="v">{{ bal.windows }}</div>
        <div class="savings-sub">
          {{ $t('learning.efficiency.restToRest', { n: bal.soc_windows ?? bal.windows }) }}<span v-if="bal.energy_windows"> · {{ $t('learning.efficiency.monthWindows', { n: bal.energy_windows }) }}</span>
          · {{ $t('learning.efficiency.overDays', { days: fmt(bal.days, 1) }) }} · {{ bal.confident ? $t('learning.efficiency.confident') : $t('learning.efficiency.collecting') }}
        </div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.efficiency.chargedInThem') }}</div>
        <div class="v">{{ fmt(bal.energy_in_kwh, 1) }} kWh</div>
        <div class="savings-sub">{{ $t('learning.efficiency.needs', { energy: fmt(item.capacity_kwh * 1.5, 1) }) }}</div>
      </div>
      <div class="card">
        <div class="k">{{ $t('learning.efficiency.unexplained') }}</div>
        <div class="v">± {{ fmt(bal.rms_error_kwh, 2) }} kWh</div>
        <div class="savings-sub">{{ $t('learning.efficiency.unexplainedSub', { energy: fmt(item.capacity_kwh * 0.03, 2) }) }}</div>
      </div>
    </div>
    <div class="subpanel">
      <h3>{{ $t('learning.efficiency.windowsTitle', { n: windowsNewestFirst.length }) }} <InfoHint>
        <i18n-t keypath="learning.efficiency.footnote" scope="global">
          <template #standby>{{ fmt(item.standby_w, 0) }}</template>
          <template #setting><code>{{ LEARNED_SETTING }}</code></template>
        </i18n-t>
      </InfoHint></h3>
      <div class="learn-scroll">
        <table>
          <thead>
            <tr>
              <th>{{ $t('learning.efficiency.col.from') }}</th><th>{{ $t('learning.efficiency.col.to') }}</th>
              <th>{{ $t('learning.efficiency.col.hours') }}</th><th>{{ $t('learning.efficiency.col.in') }}</th>
              <th>{{ $t('learning.efficiency.col.out') }}</th><th>{{ $t('learning.efficiency.col.converting') }}</th>
              <th>{{ $t('learning.efficiency.col.stored') }}</th><th>{{ $t('learning.efficiency.unexplained') }}</th>
            </tr>
          </thead>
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
        {{ $t('learning.efficiency.noWindow') }}
      </div>
    </div>
  </DetailsFold>
</template>
