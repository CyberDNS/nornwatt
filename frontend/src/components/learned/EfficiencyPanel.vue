<script setup lang="ts">
// A battery's efficiency and self-consumption, learned from its energy
// balance (and measured at the battery where it reports that).
import { computed } from 'vue'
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
const socChartTraces = computed(() => socTraces(props.item.series ?? [], fitColours()))
const socChartLayout = computed(() => socLayout(props.item.series ?? [], props.item.windows ?? [], fitColours()))
</script>

<template>
  <div class="kpis" v-if="measured">
    <div class="card">
      <div class="k">Charging, measured at the battery</div>
      <div class="v">{{ measured.charge ? fmtPct(measured.charge.efficiency) : '—' }}</div>
      <div class="savings-sub" v-if="measured.charge">
        and {{ fmt(measured.charge.loss_w, 0) }} W (± {{ fmt(measured.charge.loss_se_w, 0) }}) while charging
        · {{ fmt(measured.charge.hours, 1) }} h between {{ fmt(measured.charge.min_w, 0) }} and
        {{ fmt(measured.charge.max_w, 0) }} W{{ measured.charge.confident ? '' : ' · not enough yet' }}</div>
      <div class="savings-sub" v-else>no charging seen yet</div>
    </div>
    <div class="card">
      <div class="k">Discharging, measured at the battery</div>
      <div class="v">{{ measured.discharge ? fmtPct(measured.discharge.efficiency) : '—' }}</div>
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
      <div class="v">{{ fmtPct(bal?.efficiency) }}</div>
      <div class="savings-sub" v-if="bal">per direction · {{ fmtPct(bal.round_trip) }} round trip
        · configured {{ fmtPct(item.configured.round_trip) }}</div>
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
      <div class="v">{{ fmtPct(item.soc_check.efficiency) }}</div>
      <div class="savings-sub">per direction, with
        {{ lossText(item.soc_check.charge_loss_w, item.soc_check.discharge_loss_w) }} while converting and
        {{ fmt(item.soc_check.self_consumption_w, 0) }} W always: what the energy balance would say without the
        measurement, for comparison</div>
    </div>
    <div class="card">
      <div class="k">Plan uses</div>
      <div class="v">{{ fmtPct(item.planned.charge_efficiency) }}</div>
      <div class="savings-sub">
        {{ fmtPct(item.planned.charge_efficiency, 1) }} charge · {{ fmtPct(item.planned.discharge_efficiency, 1) }} discharge
        · {{ lossText(item.planned.charge_loss_w, item.planned.discharge_loss_w) }} while converting
        · {{ fmt(item.planned.self_consumption_w ?? 0, 0) }} W always · {{ item.status === 'learned' ? 'learned' : 'configured' }}
      </div>
    </div>
  </div>

  <div class="subpanel">
    <h3>State of charge and power</h3>
    <PlotlyChart :traces="socChartTraces" :layout="socChartLayout" height="320px" />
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
          · over {{ fmt(bal.days, 1) }} days · {{ bal.confident ? 'confident' : 'collecting' }}
        </div>
      </div>
      <div class="card">
        <div class="k">Charged in them</div>
        <div class="v">{{ fmt(bal.energy_in_kwh, 1) }} kWh</div>
        <div class="savings-sub">needs {{ fmt(item.capacity_kwh * 1.5, 1) }} kWh</div>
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
</template>
