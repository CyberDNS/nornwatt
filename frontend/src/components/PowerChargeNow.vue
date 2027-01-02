<script setup lang="ts">
import type { PowerChargeStatus, StatusDevice } from '../api'
import { computed } from 'vue'
import { fmt, fmtDateTime, fmtTime } from '../lib/format'
import { fmtPrice, priceScale } from '../lib/money'
import DetailsFold from './DetailsFold.vue'

// Power-dependent grid charges (threshold / month peak) in the bar at the
// bottom: what the running quarter of an hour draws from the grid against
// what it may draw without a charge; the rest one step deeper.
const props = defineProps<{ pc: PowerChargeStatus, devices: StatusDevice[] }>()

const INTERVAL_H = 0.25
const kw = (v: number | null | undefined) => (v == null ? '—' : `${fmt(v, 1)} kW`)

const until = computed(() => fmtTime(new Date(new Date(props.pc.interval_start).getTime() + INTERVAL_H * 3600_000).toISOString()))
const average = computed(() => props.pc.interval_average_kw ?? props.pc.interval_import_kwh / INTERVAL_H)
// Share of the quarter's charge-free energy already drawn.
const used = computed(() => {
  const free = props.pc.free_kw
  if (free == null || free <= 0) return null
  return props.pc.interval_import_kwh / (free * INTERVAL_H)
})
const tone = computed(() => (used.value == null ? null : used.value > 1 ? 'bad' : used.value > 0.85 ? 'warn' : null))
const label = (id: string) => props.devices.find(d => d.device_id === id)?.label ?? id
const heldBack = computed(() => Object.keys(props.pc.curtailed ?? {}).map(label))
const minimum = computed(() => Math.max(0, ...props.pc.peaks.map(p => p.minimum_kw)))
</script>

<template>
  <section class="quarter" data-testid="power-charges-now" :aria-label="$t('home.powerCharges.title')">
    <div class="quarter-row">
      <span>{{ $t('shell.nowBar.quarter') }}</span>
      <strong data-testid="quarter-value">{{ pc.free_kw != null && pc.free_kw > 0
        ? $t('shell.nowBar.quarterOf', { used: fmt(average, 1), free: kw(pc.free_kw) }) : kw(average) }}</strong>
    </div>
    <div
      v-if="used != null" class="quarter-bar" role="meter" :aria-valuenow="Math.round(used * 100)" aria-valuemin="0" aria-valuemax="100"
      :aria-label="$t('shell.nowBar.quarter')"
    >
      <i :class="tone" :style="{ width: Math.min(100, used * 100) + '%' }" />
    </div>
    <p class="quarter-sub">
      {{ $t('shell.nowBar.quarterUntil', { time: until }) }}
      <strong v-if="tone" :class="tone" data-testid="quarter-tone">· {{ tone === 'bad' ? $t('shell.nowBar.aboveLimit') : $t('shell.nowBar.nearLimit') }}</strong>
    </p>
    <p v-if="heldBack.length" class="quarter-sub" data-testid="power-charges-curtailed">
      {{ $t('shell.nowBar.heldBack', { devices: heldBack.join(', ') }) }}
    </p>
    <DetailsFold id="bar.powerCharges">
      <dl class="pc-figures" data-testid="power-charges-details">
        <div v-if="pc.peaks.length">
          <dt>{{ $t('home.powerCharges.peak') }}</dt>
          <dd>{{ kw(pc.month_peak_kw) }}</dd>
          <span v-if="pc.month_peak_at" class="link-row-sub">{{ fmtDateTime(pc.month_peak_at) }}</span>
        </div>
        <div>
          <dt>{{ $t('home.powerCharges.free') }}</dt>
          <dd>{{ kw(pc.free_kw) }}</dd>
          <span class="link-row-sub">{{ $t('home.powerCharges.intervalEnergy', { used: fmt(pc.interval_import_kwh, 2), free: fmt((pc.free_kw ?? 0) * INTERVAL_H, 2) }) }}</span>
          <span v-if="pc.planned_import_kw != null" class="link-row-sub block">{{ $t('home.powerCharges.planned', { power: kw(pc.planned_import_kw) }) }}</span>
        </div>
        <div v-for="(th, i) in pc.thresholds" :key="'t' + i">
          <dt>{{ $t('home.powerCharges.threshold') }}</dt>
          <dd>{{ kw(th.threshold_kw) }}</dd>
          <span class="link-row-sub">{{ $t('home.powerCharges.excess', { price: fmtPrice(th.excess_per_kwh, priceScale().short) }) }}</span>
        </div>
        <div v-if="minimum > 0">
          <dt>{{ $t('home.powerCharges.minimum') }}</dt>
          <dd>{{ kw(minimum) }}</dd>
        </div>
      </dl>
    </DetailsFold>
  </section>
</template>

<style scoped>
.quarter { margin: 0 0 14px; }
.quarter-row { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap; }
.quarter-row strong { font-weight: 650; font-variant-numeric: tabular-nums; white-space: nowrap; }
.quarter-bar { height: 8px; border-radius: 4px; background: var(--border); margin: 6px 0 4px; overflow: hidden; }
.quarter-bar i { display: block; height: 100%; border-radius: 4px; background: var(--muted-foreground); }
.quarter-bar i.warn { background: var(--warning); }
.quarter-bar i.bad { background: var(--danger); }
.quarter-sub { margin: 2px 0 0; font-size: .82rem; color: var(--muted-foreground); }
.quarter-sub strong.warn { color: var(--warning); }
.quarter-sub strong.bad { color: var(--danger); }
.pc-figures { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px 18px; margin: 0; }
.pc-figures dt { color: var(--muted-foreground); font-size: .76rem; }
.pc-figures dd { margin: 0; font-size: 1.05rem; font-weight: 650; font-variant-numeric: tabular-nums; }
.pc-figures .link-row-sub { white-space: normal; }
.block { display: block; }
</style>
