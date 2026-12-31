<script setup lang="ts">
import type { Component } from 'vue'
import type { FlowTone } from '@/composables/usePowerFlow'
import { ArrowDownToLine, ArrowUpFromLine, Bell, BatteryCharging, BatteryMedium, Car, FlaskConical, Heater, House, Sun, UtilityPole } from '@lucide/vue'
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { usePowerFlow } from '@/composables/usePowerFlow'
import { fmt, fmtAgo, fmtPower } from '@/lib/format'
import { fmtPrice } from '@/lib/money'
import { injectStatus, injectStatusError } from '@/composables/useStatus'
import { usePolling } from '@/composables/usePolling'
import { t } from '@/i18n'
import { backendText } from '@/i18n/backend'

// The always-visible bar at the bottom: what the house is doing right now.
const status = injectStatus()
const statusError = injectStatusError()
const { tiles, batterySocPct } = usePowerFlow(status)

interface Item {
  id: string
  icon: Component
  value: string
  label: string
  /** The label on a phone, where there is room for one word. */
  short: string
  tone: FlowTone
  to: string
  /** Shown on phones too; the others need a wider bar. */
  primary: boolean
}

const TONE: Record<FlowTone, string> = {
  ok: 'text-success', bad: 'text-danger', accent: 'text-info', muted: 'text-muted-foreground',
}

// A tile's direction is a code ('producing', 'idle', …); its words are chosen here.
const items = computed<Item[]>(() => tiles.value.map((tile): Item => {
  switch (tile.id) {
    case 'solar':
      return {
        id: tile.id, icon: Sun, value: fmtPower(tile.w),
        label: tile.dir === 'idle' ? t('shell.statusBar.solarIdle') : t('shell.statusBar.solarProducing'),
        short: t('shell.statusBar.solarShort'), tone: tile.tone === 'ok' ? 'ok' : 'muted', to: '/', primary: true,
      }
    case 'grid':
      return {
        id: tile.id, icon: UtilityPole, value: fmtPower(tile.w),
        label: tile.dir === 'importing' ? t('shell.statusBar.gridImporting')
          : tile.dir === 'exporting' ? t('shell.statusBar.gridExporting') : t('shell.statusBar.gridIdle'),
        short: tile.dir === 'importing' ? t('shell.statusBar.importing')
          : tile.dir === 'exporting' ? t('shell.statusBar.exporting') : t('shell.statusBar.gridShort'),
        tone: tile.tone, to: '/', primary: true,
      }
    case 'battery': {
      const soc = batterySocPct.value
      const power = fmtPower(tile.w)
      const label = tile.dir === 'charging'
        ? (soc != null ? t('shell.statusBar.batteryChargingPower', { power }) : t('shell.statusBar.batteryCharging'))
        : tile.dir === 'discharging'
          ? (soc != null ? t('shell.statusBar.batteryDischargingPower', { power }) : t('shell.statusBar.batteryDischarging'))
          : t('shell.statusBar.batteryIdle')
      return {
        id: tile.id, icon: tile.dir === 'charging' ? BatteryCharging : BatteryMedium,
        value: soc != null ? `${fmt(soc, 0)} %` : power,
        label,
        short: tile.dir === 'charging' ? t('shell.statusBar.charging')
          : tile.dir === 'discharging' ? t('shell.statusBar.discharging') : t('shell.statusBar.batteryShort'),
        tone: tile.tone, to: '/batteries', primary: true,
      }
    }
    case 'ev':
      return {
        id: tile.id, icon: Car, value: fmtPower(tile.w),
        label: tile.dir === 'charging' ? t('shell.statusBar.carsCharging') : t('shell.statusBar.carsIdle'),
        short: t('shell.statusBar.carsShort'), tone: tile.tone, to: '/cars', primary: false,
      }
    case 'heating':
      return {
        id: tile.id, icon: Heater, value: fmtPower(tile.w),
        label: tile.dir === 'running' ? t('shell.statusBar.heatingRunning') : t('shell.statusBar.heatingIdle'),
        short: t('shell.statusBar.heatingShort'), tone: 'muted', to: '/heating', primary: false,
      }
    default:
      return {
        id: tile.id, icon: House, value: fmtPower(tile.w), label: t('shell.statusBar.consuming', { label: tile.label }),
        short: tile.label, tone: 'muted', to: '/', primary: false,
      }
  }
}))

// Active alerts of the health checks: how many, and how serious.
const alerts = computed(() => status.value?.alerts)

const importPrice = computed(() => status.value?.current_price_per_kwh)
const exportPrice = computed(() => status.value?.pv_opportunity_price_per_kwh)

// Freshness of the live data.
const now = ref(Date.now())
usePolling(() => { now.value = Date.now() }, 5000, { immediate: false })
const ago = computed(() => fmtAgo(status.value?.timestamp, now.value))
const stale = computed(() => !!statusError.value
  || (status.value != null && now.value - new Date(status.value.timestamp).getTime() > 90_000))
</script>

<template>
  <footer
    class="bg-sidebar/95 fixed inset-x-0 bottom-0 z-30 h-[var(--statusbar-h)] border-t pb-[var(--device-inset-bottom)] backdrop-blur"
    :aria-label="$t('shell.statusBar.label')" data-testid="status-bar"
  >
    <div
      class="flex h-full items-center gap-0.5 overflow-x-auto pr-[calc(var(--device-inset-right)+0.375rem)] pl-[calc(var(--device-inset-left)+0.375rem)] sm:gap-1 md:gap-2 md:px-4"
    >
      <template v-if="items.length">
        <RouterLink
          v-for="item in items" :key="item.id" :to="item.to" :data-testid="'status-' + item.id"
          class="hover:bg-sidebar-accent shrink-0 items-center gap-1.5 rounded-lg px-1 py-1.5 transition-colors sm:gap-2.5 sm:px-2.5"
          :class="item.primary ? 'flex' : 'hidden sm:flex'"
        >
          <component :is="item.icon" class="size-5 shrink-0" :class="TONE[item.tone]" />
          <span class="flex flex-col leading-tight">
            <span class="text-[0.88rem] font-semibold tabular-nums sm:text-[0.95rem]">{{ item.value }}</span>
            <span class="text-muted-foreground hidden text-[11px] whitespace-nowrap sm:inline">{{ item.label }}</span>
            <span class="text-muted-foreground text-[11px] whitespace-nowrap sm:hidden">{{ item.short }}</span>
          </span>
        </RouterLink>
      </template>
      <span v-else class="text-muted-foreground px-2 text-sm">{{ statusError ? $t('shell.statusBar.noLiveData') : $t('shell.statusBar.loading') }}</span>

      <span class="min-w-1 flex-1" />

      <RouterLink
        v-if="importPrice != null" to="/plan" data-testid="status-price"
        class="hover:bg-sidebar-accent flex shrink-0 items-center gap-2 rounded-lg px-1 py-1.5 transition-colors sm:gap-2.5 sm:px-2.5"
      >
        <ArrowDownToLine class="text-muted-foreground hidden size-5 shrink-0 sm:block" />
        <span class="flex flex-col leading-tight">
          <span class="text-[0.88rem] font-semibold tabular-nums sm:text-[0.95rem]">{{ fmtPrice(importPrice) }}</span>
          <span class="text-muted-foreground text-[11px] whitespace-nowrap"><i18n-t keypath="shell.statusBar.perKwh" scope="global"><template #price><span class="hidden sm:inline">{{ $t('shell.statusBar.importPrice') }}</span><span class="sm:hidden">{{ $t('shell.statusBar.price') }}</span></template></i18n-t></span>
        </span>
      </RouterLink>
      <RouterLink
        v-if="exportPrice != null" to="/plan"
        class="hover:bg-sidebar-accent hidden shrink-0 items-center gap-2.5 rounded-lg px-2.5 py-1.5 transition-colors lg:flex"
      >
        <ArrowUpFromLine class="text-muted-foreground size-5 shrink-0" />
        <span class="flex flex-col leading-tight">
          <span class="text-[0.88rem] font-semibold tabular-nums sm:text-[0.95rem]">{{ fmtPrice(exportPrice) }}</span>
          <span class="text-muted-foreground text-[11px] whitespace-nowrap">{{ $t('shell.statusBar.exportPricePerKwh') }}</span>
        </span>
      </RouterLink>

      <RouterLink
        v-if="alerts?.count" to="/alerts" data-testid="status-alerts"
        class="flex shrink-0 items-center gap-1 rounded-full px-2 py-1 text-xs font-semibold sm:gap-1.5 sm:px-2.5"
        :class="alerts.severity === 'critical' ? 'bg-danger-soft text-danger'
          : alerts.severity === 'warning' ? 'bg-warning-soft text-warning' : 'bg-muted text-muted-foreground'"
        :title="alerts.active.map(a => backendText(a.title)).join('\n')"
      >
        <Bell class="size-3.5" /> {{ alerts.count }}<span class="hidden sm:inline">&nbsp;{{ $t('shell.statusBar.alerts', alerts.count) }}</span>
      </RouterLink>

      <RouterLink
        v-if="status?.dry_run" to="/settings/control" data-testid="status-dry-run"
        class="bg-warning-soft text-warning flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold"
        :title="$t('shell.statusBar.dryRunTitle')"
      >
        <FlaskConical class="size-3.5" /> {{ $t('shell.statusBar.dryRun') }}
      </RouterLink>

      <span
        class="text-muted-foreground hidden shrink-0 items-center gap-1.5 pr-1 pl-2 text-xs whitespace-nowrap md:flex"
        :title="statusError ?? undefined"
      >
        <span class="size-2 rounded-full" :class="stale ? 'bg-danger' : 'bg-success animate-pulse'" />
        {{ statusError ? $t('shell.statusBar.offline') : ago ? $t('shell.statusBar.updated', { ago }) : $t('shell.statusBar.connecting') }}
      </span>
    </div>
  </footer>
</template>
