<script setup lang="ts">
// One device right now (lib/deviceNow): its kind as an icon (in colour while
// it draws or gives power), its name with what it does as badges, its power
// with a bar against what it can draw (a battery's both ways), its second
// figure where it has one (a charge level with the target, a temperature)
// and, below, what the plan changes next.  *today* adds a small line with
// what the device did since midnight (the full list of devices shows it).
import type { Component } from 'vue'
import type { BadgeIcon, DeviceNowRow, NowKind } from '../../lib/deviceNow'
import {
  ArrowDownLeft, ArrowDownRight, ArrowUpRight, Calculator, CirclePause, Clock, EvCharger, Eye, Flame, Link2, Plug,
  Power, Snowflake, Sun, Target, TriangleAlert, Unplug, Zap,
} from '@lucide/vue'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { powerBar } from '../../lib/deviceNow'
import { colours } from '../../stores/appearance'
import type { GroupKey } from '../../lib/colors'
import { fmt, fmtPower } from '../../lib/format'
import { PURPOSE_ICONS } from '../../lib/purposes'
import { t } from '../../i18n'

// *to*: the device's page; the whole row is the link (none: a plain row).
const props = defineProps<{ row: DeviceNowRow, to?: string | null, scaleW?: number, today?: string | null }>()

const KIND_ICON: Record<NowKind, Component> = {
  battery: PURPOSE_ICONS.storage, car: PURPOSE_ICONS.mobility,
  heating: PURPOSE_ICONS.heating_cooling, appliance: PURPOSE_ICONS.appliance,
  solar: PURPOSE_ICONS.generation, charger: EvCharger, meter: PURPOSE_ICONS.metering,
}
const BADGE_ICON: Record<BadgeIcon, Component> = {
  charge: Zap, discharge: ArrowDownLeft, heat: Flame, cool: Snowflake, run: Power, idle: CirclePause, plug: Plug, unplug: Unplug,
  sun: Sun, import: ArrowDownRight, export: ArrowUpRight, alert: TriangleAlert, observe: Eye, through: Link2,
  calculated: Calculator, estimated: Calculator,
}
const bar = computed(() => powerBar(props.row, props.scaleW ?? 1000))
// The device's colour (lib/colors): the same as in its charts.
const KIND_GROUP: Record<NowKind, GroupKey> = {
  battery: 'battery', car: 'car', charger: 'car', heating: 'heating', appliance: 'appliance', solar: 'solar', meter: 'grid_import',
}
const tone = computed(() => ({ '--tone': colours().device(props.row.id, KIND_GROUP[props.row.kind]) }))
const pct = (v: number) => Math.min(Math.max(v, 0), 100)
const power = computed(() => (props.row.learning
  ? ''
  : props.row.estimated
  ? t('common.approx', { value: fmtPower(props.row.powerW) })
  : fmtPower(Math.abs(props.row.powerW))))
</script>

<template>
  <component
    :is="to ? RouterLink : 'div'" :to="to || undefined" :class="['now-row', `kind-${row.kind}`, { active: row.active }]" :style="tone"
    :data-testid="`device-now-${row.id}`" :data-kind="row.kind"
  >
    <span class="now-icon" aria-hidden="true"><component :is="KIND_ICON[row.kind]" :size="16" /></span>
    <span class="now-name">{{ row.label }}</span>
    <span class="now-badges">
      <span v-for="b in row.badges" :key="b.text" :class="['now-badge', b.tone]">
        <component :is="BADGE_ICON[b.icon]" :size="12" aria-hidden="true" />{{ b.text }}
      </span>
    </span>

    <span :class="['now-gauge', { 'two-way': bar.twoWay }]" :title="$t('devices.now.power', { power })">
      <span v-if="bar.twoWay" class="now-gauge-mid" />
      <span
        class="now-gauge-fill"
        :style="bar.twoWay
          ? { width: bar.share * 50 + '%', [bar.out ? 'right' : 'left']: '50%' }
          : { width: bar.share * 100 + '%', left: 0 }"
      />
    </span>
    <span class="now-figure now-power" :data-testid="`device-now-power-${row.id}`">{{ power }}</span>

    <template v-if="row.socPct != null">
      <span class="now-gauge soc" :title="$t('devices.now.chargeLevel', { pct: fmt(row.socPct, 0) })">
        <span class="now-gauge-fill" :style="{ width: pct(row.socPct) + '%', left: 0 }" />
        <span v-if="row.targetPct != null" class="now-target" :style="{ left: pct(row.targetPct) + '%' }" />
      </span>
      <span class="now-figure">{{ fmt(row.socPct, 0) }} %</span>
    </template>
    <span v-else-if="row.value" class="now-figure now-value">{{ row.value }}</span>

    <span v-if="row.goal || row.next || row.warning" class="now-next">
      <span v-if="row.goal"><Target :size="12" aria-hidden="true" />{{ row.goal }}</span>
      <span v-if="row.warning" class="now-warning"><TriangleAlert :size="12" aria-hidden="true" />{{ row.warning }}</span>
      <span v-if="row.next"><Clock :size="12" aria-hidden="true" />{{ row.next }}</span>
    </span>
    <span v-if="today" class="now-today" data-testid="device-today">{{ $t('devices.today', { today }) }}</span>
  </component>
</template>

<style scoped>
.now-row {
  --tone: var(--series-neutral);
  display: grid; grid-template-columns: 30px minmax(0, 1fr) 64px 4.4rem;
  grid-template-areas: "icon name gauge power" "icon badges second second-v" ". next next next" ". today today today";
  align-items: center; column-gap: 10px; row-gap: 3px;
  padding: 9px 4px; border-top: 1px solid var(--border); border-radius: 6px; font-size: .88rem; min-width: 0;
}
.now-row:first-of-type { border-top: none; }
a.now-row:hover { background: var(--accent); }

.now-icon {
  grid-area: icon; align-self: start; display: inline-flex; align-items: center; justify-content: center;
  width: 30px; height: 30px; border-radius: 50%; background: var(--muted); color: var(--muted-foreground);
}
.active .now-icon { background: color-mix(in srgb, var(--tone) 16%, transparent); color: var(--tone); }
.now-name { grid-area: name; font-weight: 600; min-width: 0; overflow-wrap: anywhere; line-height: 1.3; }
.now-badges { grid-area: badges; display: flex; flex-wrap: wrap; gap: 4px; min-width: 0; }
.now-badge {
  display: inline-flex; align-items: center; gap: 3px; max-width: 100%; padding: 0 7px; border-radius: 999px;
  font-size: .72rem; font-weight: 550; line-height: 1.2; min-height: 1.5rem; padding-block: 3px; overflow-wrap: break-word; min-width: 0;
  border: 1px solid var(--border); color: var(--muted-foreground);
}
.now-badge.on { border-color: transparent; background: color-mix(in srgb, var(--tone) 16%, transparent); color: var(--tone); }
.now-badge.info { color: var(--foreground); }
.now-badge.muted { border-style: dashed; }
.now-badge.warn { border-color: transparent; background: var(--warning-soft); color: var(--warning); }

.now-gauge { grid-area: gauge; position: relative; height: 6px; border-radius: 3px; background: var(--muted); overflow: hidden; }
.now-gauge-fill { position: absolute; top: 0; bottom: 0; border-radius: 4px; background: var(--tone); transition: width .4s; }
.now-gauge-mid { position: absolute; left: 50%; top: -1px; bottom: -1px; width: 1px; background: var(--border); }
/* the charge level as a small battery: an outlined bar with a cap */
.now-gauge.soc { grid-area: second; overflow: visible; height: 12px; border-radius: 3px; background: none;
  border: 1.5px solid var(--muted-foreground); margin-right: 3px; }
.now-gauge.soc::after { content: ''; position: absolute; right: -4.5px; top: 2.5px; width: 2.5px; height: 4px;
  border-radius: 0 1px 1px 0; background: var(--muted-foreground); }
.now-gauge.soc .now-gauge-fill { top: 1px; bottom: 1px; left: 1px !important; max-width: calc(100% - 2px); border-radius: 1.5px; background: var(--primary); }
.now-target { position: absolute; top: -3px; bottom: -3px; width: 2px; margin-left: -1px; background: var(--foreground); border-radius: 1px; }
.now-figure { font-variant-numeric: tabular-nums; font-weight: 600; white-space: nowrap; text-align: right; }
.now-power { grid-area: power; }
.now-figure:not(.now-power) { grid-area: second-v; }
.now-value { grid-column: second-start / second-v-end; }
.now-next { grid-area: next; display: flex; flex-wrap: wrap; gap: 2px 12px; color: var(--muted-foreground); font-size: .76rem; }
.now-warning { color: var(--destructive); }
.now-today { grid-area: today; color: var(--muted-foreground); font-size: .76rem; font-variant-numeric: tabular-nums; }
.now-next > span { display: inline-flex; align-items: center; gap: 4px; }
</style>
