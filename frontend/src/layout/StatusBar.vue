<script setup lang="ts">
import type { Notice } from '@/composables/useNotices'
import type { GroupKey } from '@/lib/colors'
import { ArrowRight, Bell, CircleAlert, TriangleAlert, X } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import PowerChargeNow from '@/components/PowerChargeNow.vue'
import { Button } from '@/components/ui/button'
import { useNotices } from '@/composables/useNotices'
import { usePolling } from '@/composables/usePolling'
import { injectStatus, injectStatusError } from '@/composables/useStatus'
import { t } from '@/i18n'
import { fmtAgo } from '@/lib/format'
import { fmtPrice } from '@/lib/money'
import { barFigures, barPower, runningNow, stripKey, stripNotices } from '@/lib/nowBar'
import { colours } from '@/stores/appearance'
import { chargers, vehicles } from '@/stores/inventory'

// The bar at the bottom of every page: what the house does now.  A tap
// opens it upwards: the warnings, the running quarter of an hour with a
// power charge, and everything that draws power.  A new warning shows as a
// strip just above it.
const status = injectStatus()
const statusError = injectStatusError()
const route = useRoute()
const router = useRouter()
const { notices, count, hints, applying } = useNotices()

const figures = computed(() => barFigures(status.value))
const running = computed(() => runningNow(status.value, vehicles.value, chargers.value))
const runningMax = computed(() => Math.max(1, ...running.value.map(r => r.powerW)))
const colourOf = (group: GroupKey | null, id?: string) => {
  if (!group) return undefined
  return id ? colours().device(id, group) : colours().group(group)
}
const critical = computed(() => notices.value.some(n => n.tone === 'danger'))
const exportPrice = computed(() => status.value?.pv_opportunity_price_per_kwh)

// ── open and close ──
const open = ref(false)
const root = ref<HTMLElement | null>(null)
const toggleButton = ref<HTMLButtonElement | null>(null)
function setOpen(value: boolean, focus = false) {
  open.value = value
  // What the open bar shows has been seen: it does not come back as a strip.
  if (value) closeStrip(...strip.value)
  if (!value && focus) nextTick(() => toggleButton.value?.focus())
}
function onKey(e: KeyboardEvent) {
  if (open.value && e.key === 'Escape') setOpen(false, true)
}
function onPointer(e: PointerEvent) {
  if (open.value && root.value && !root.value.contains(e.target as Node)) setOpen(false)
}
// A link in it leads away: it closes at once, also when the page is the same.
function onSheetClick(e: MouseEvent) {
  if ((e.target as Element | null)?.closest('a[href]')) setOpen(false)
}
// Going to another page closes it (not the first navigation, which can end
// after the bar was opened: the bar is drawn before the page is loaded).
router.isReady().then(() => watch(() => route.path, () => { open.value = false }))

// ── the strip: new warnings, until closed ──
const STORE = 'nornwatt.stripClosed'
const closed = ref<Set<string>>(new Set())
try {
  closed.value = new Set(JSON.parse(sessionStorage.getItem(STORE) ?? '[]'))
} catch { /* storage blocked */ }
function closeStrip(...ns: Notice[]) {
  if (!ns.length) return
  closed.value = new Set([...closed.value, ...ns.map(stripKey)])
  try { sessionStorage.setItem(STORE, JSON.stringify([...closed.value])) } catch { /* storage blocked */ }
}
// The summed-up "more alerts" line is no strip of its own.
const strip = computed(() => stripNotices(notices.value.filter(n => n.kind !== 'more-alerts'), closed.value))
const shown = computed(() => (open.value ? null : strip.value[0] ?? null))

// A new warning is announced: critical ones at once, the others politely.
const announcePolite = ref('')
const announceUrgent = ref('')
const seen = new Set<string>()
watch(strip, (list) => {
  const fresh = list.filter(n => !seen.has(stripKey(n)))
  list.forEach(n => seen.add(stripKey(n)))
  if (!fresh.length) return
  const words = (n: Notice) => (n.tone === 'danger' ? `${t('shell.nowBar.critical')}: ${n.text}` : n.text)
  const urgent = fresh.filter(n => n.tone === 'danger')
  const polite = fresh.filter(n => n.tone !== 'danger')
  if (urgent.length) announceUrgent.value = urgent.map(words).join(' ')
  if (polite.length) announcePolite.value = polite.map(words).join(' ')
}, { immediate: true })

// ── freshness of the live data ──
const now = ref(Date.now())
usePolling(() => { now.value = Date.now() }, 5000, { immediate: false })
const ago = computed(() => fmtAgo(status.value?.timestamp, now.value))
const stale = computed(() => !!statusError.value
  || (status.value != null && now.value - new Date(status.value.timestamp).getTime() > 90_000))
const freshness = computed(() => statusError.value ? t('shell.nowBar.offline')
  : !ago.value ? t('shell.nowBar.connecting')
    : stale.value ? t('shell.nowBar.stale', { ago: ago.value }) : t('shell.nowBar.updated', { ago: ago.value }))

// ── the space the bar takes, kept clear at the end of every page ──
let observer: ResizeObserver | null = null
onMounted(() => {
  document.addEventListener('keydown', onKey)
  document.addEventListener('pointerdown', onPointer)
  if (root.value && typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(() => {
      if (root.value) document.documentElement.style.setProperty('--nowbar-h', `${root.value.offsetHeight}px`)
    })
    observer.observe(root.value)
  }
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKey)
  document.removeEventListener('pointerdown', onPointer)
  observer?.disconnect()
  document.documentElement.style.removeProperty('--nowbar-h')
})
</script>

<template>
  <div ref="root" class="now-bar" :class="{ open }" data-testid="status-bar">
    <div class="sr-only" aria-live="polite" data-testid="strip-announce">{{ announcePolite }}</div>
    <div class="sr-only" aria-live="assertive">{{ announceUrgent }}</div>

    <div v-if="shown" class="strip" :class="shown.tone" data-testid="strip" :data-notice="shown.kind" :data-alert="shown.alert">
      <button type="button" class="strip-text" @click="setOpen(true)">
        <component :is="shown.tone === 'danger' ? CircleAlert : TriangleAlert" class="size-4.5 shrink-0" aria-hidden="true" />
        <span class="min-w-0">
          <strong v-if="shown.tone === 'danger'" class="crit">{{ $t('shell.nowBar.critical') }}</strong>
          {{ shown.text }}
        </span>
        <span v-if="strip.length > 1" class="strip-more">{{ $t('shell.nowBar.moreStrip', { n: strip.length - 1 }) }}</span>
      </button>
      <button type="button" class="strip-close" :aria-label="$t('shell.nowBar.closeStrip')" data-testid="strip-close" @click="closeStrip(shown)">
        <X class="size-5" />
      </button>
    </div>

    <footer class="bar" :aria-label="$t('shell.nowBar.label')">
      <button
        ref="toggleButton" type="button" class="bar-toggle" :aria-expanded="open" aria-controls="now-sheet"
        :title="open ? $t('shell.nowBar.close') : $t('shell.nowBar.open')" data-testid="bar-toggle" @click="setOpen(!open)"
      >
        <span class="sr-only">{{ $t('shell.nowBar.label') }}:</span>
        <span v-if="stale" class="stale" data-testid="status-stale">{{ freshness }}</span>
        <span v-else class="grip" aria-hidden="true" />
        <span v-if="figures.length" class="figures" :class="{ 'with-badge': count > 0 || hints > 0 }" :style="{ '--n': figures.length }">
          <span v-for="f in figures" :key="f.id" class="figure" :data-testid="'status-' + f.id">
            <b :style="f.group ? { color: colourOf(f.group) } : undefined" :class="{ active: f.group }">{{ f.value }}</b>
            <small>{{ f.word }}</small>
          </span>
          <span
            v-if="count > 0" class="badge" :class="critical ? 'danger' : 'warning'" data-testid="status-alerts"
            :title="$t('shell.nowBar.warnings', { n: count }, count)"
          >
            <span class="sr-only">{{ $t('shell.nowBar.warnings', { n: count }, count) }}{{ critical ? `, ${$t('shell.nowBar.critical')}` : '' }}</span>
            <span aria-hidden="true" class="badge-inner">
              <CircleAlert v-if="critical" class="size-3" />{{ count }}
            </span>
          </span>
          <!-- Info alerts only: their number, quiet, no warning. -->
          <span
            v-else-if="hints > 0" class="badge muted" data-testid="status-hints"
            :title="$t('shell.nowBar.hintsTitle')"
          >
            <span class="sr-only">{{ $t('shell.nowBar.hints', { n: hints }, hints) }}</span>
            <span aria-hidden="true" class="badge-inner"><Bell class="size-3" />{{ hints }}</span>
          </span>
        </span>
        <span v-else class="empty">{{ statusError ? $t('shell.nowBar.noLiveData') : $t('shell.nowBar.loading') }}</span>
      </button>

      <div v-if="open" id="now-sheet" class="sheet" data-testid="bar-sheet" @click="onSheetClick">
        <ul v-if="notices.length" class="warns" data-testid="bar-warnings">
          <li
            v-for="n in notices" :key="n.id" :class="n.tone" :data-notice="n.kind" :data-alert="n.alert"
            data-testid="bar-warning"
          >
            <component :is="n.tone === 'danger' ? CircleAlert : TriangleAlert" class="size-4.5 mt-0.5 shrink-0" aria-hidden="true" />
            <span class="min-w-0 flex-1">
              <span class="block font-medium">
                <strong v-if="n.tone === 'danger'" class="crit">{{ $t('shell.nowBar.critical') }}</strong>
                {{ n.text }}
              </span>
              <span v-if="n.detail" class="detail">{{ n.detail }}</span>
              <ul v-if="n.items?.length" class="items" data-testid="config-problems">
                <li v-for="item in n.items" :key="item">{{ item }}</li>
              </ul>
              <span v-if="n.action" class="mt-2 block">
                <Button v-if="n.action.to" as-child size="sm" :class="n.tone === 'danger' ? 'act-danger' : 'act-warning'">
                  <RouterLink :to="n.action.to">{{ n.action.label }} <ArrowRight class="size-3.5" /></RouterLink>
                </Button>
                <Button v-else size="sm" :disabled="applying" :class="n.tone === 'danger' ? 'act-danger' : 'act-warning'" @click="n.action.run?.()">
                  {{ n.action.label }}
                </Button>
              </span>
            </span>
          </li>
          <li class="all-alerts"><RouterLink to="/alerts" class="section-link">{{ $t('shell.nowBar.allAlerts') }}</RouterLink></li>
        </ul>

        <p v-if="hints > 0" class="hints">
          <RouterLink to="/alerts" class="hints-link" data-testid="bar-hints" :title="$t('shell.nowBar.hintsTitle')">
            <Bell class="size-3.5" aria-hidden="true" />{{ $t('shell.nowBar.hints', { n: hints }, hints) }} ›
          </RouterLink>
        </p>

        <p v-if="status?.current_price_per_kwh != null" class="prices" data-testid="status-export-price">
          <span>{{ $t('shell.nowBar.pricePerKwh') }}</span>
          <span class="prices-values">
            <span data-testid="status-price-import">{{ $t('shell.nowBar.priceFrom', { price: fmtPrice(status.current_price_per_kwh) }) }}</span>
            <span v-if="exportPrice != null">{{ $t('shell.nowBar.priceTo', { price: fmtPrice(exportPrice) }) }}</span>
          </span>
        </p>

        <PowerChargeNow v-if="status?.power_charges" :pc="status.power_charges" :devices="status.devices ?? []" />

        <section aria-labelledby="running-now" data-testid="running-now">
          <div class="head">
            <h2 id="running-now">{{ $t('shell.nowBar.running') }}</h2>
            <RouterLink to="/devices" class="section-link">{{ $t('shell.nowBar.allDevices') }}</RouterLink>
          </div>
          <ul v-if="running.length" class="run">
            <li v-for="r in running" :key="r.id" data-testid="running-item">
              <RouterLink :to="r.to">
                <span class="run-name">{{ r.label }}<small v-if="r.note">{{ r.note }}</small><small v-if="r.estimated">{{ $t('shell.nowBar.estimated') }}</small></span>
                <span class="run-bar" aria-hidden="true"><i :style="{ width: (r.powerW / runningMax * 100) + '%', background: colourOf(r.group, r.colorId) }" /></span>
                <b>{{ r.estimated ? '≈ ' : '' }}{{ barPower(r.powerW) }}</b>
              </RouterLink>
            </li>
          </ul>
          <p v-else class="none">{{ $t('shell.nowBar.nothingRunning') }}</p>
        </section>
        <p class="fresh" :class="{ bad: stale }">{{ freshness }}</p>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.now-bar {
  position: fixed; inset: auto 0 0 0; z-index: 30;
  padding-bottom: var(--device-inset-bottom);
  background: var(--card); border-top: 1px solid var(--border); box-shadow: 0 -4px 18px #0000000f;
}
.strip {
  display: flex; align-items: center; gap: 4px; min-height: 44px;
  padding: 0 calc(var(--device-inset-right) + 2px) 0 calc(var(--device-inset-left) + 14px);
  border-bottom: 1px solid var(--border); font-size: .92rem;
}
.strip.warning { background: var(--warning-soft); }
.strip.danger { background: var(--danger-soft); }
.strip-text { all: unset; cursor: pointer; flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; padding: 8px 0; color: var(--foreground); }
.strip-text:focus-visible, .strip-close:focus-visible, .bar-toggle:focus-visible { outline: 3px solid var(--ring); outline-offset: -3px; }
.strip.warning svg { color: var(--warning); }
.strip.danger svg, .crit { color: var(--danger); }
.crit { font-weight: 700; margin-right: 4px; }
.strip-more { flex: none; color: var(--muted-foreground); font-size: .82rem; }
.strip-close { all: unset; cursor: pointer; flex: none; width: 44px; height: 44px; display: grid; place-items: center; color: var(--muted-foreground); }
.bar { max-height: calc(100svh - 24px - var(--device-inset-top)); display: flex; flex-direction: column; }
.bar-toggle {
  all: unset; box-sizing: border-box; cursor: pointer; display: block; width: 100%;
  min-height: calc(var(--statusbar-h) - var(--device-inset-bottom));
  padding: 0 calc(var(--device-inset-right) + 8px) 8px calc(var(--device-inset-left) + 8px);
}
.grip { display: block; width: 34px; height: 4px; border-radius: 2px; background: var(--border); margin: 6px auto 5px; }
.stale { display: block; text-align: center; font-size: .72rem; line-height: 15px; color: var(--danger); }
.figures { display: grid; grid-template-columns: repeat(var(--n), auto); justify-content: space-around; column-gap: 6px; max-width: 1088px; margin: 0 auto; align-items: center; }
.figures.with-badge { grid-template-columns: repeat(var(--n), auto) 30px; justify-content: space-between; }
.figure { display: block; text-align: center; min-width: 0; }
.figure b { display: block; font-size: 1rem; font-weight: 600; white-space: nowrap; letter-spacing: -.01em; font-variant-numeric: tabular-nums; }
.figure small { display: block; font-size: .74rem; color: var(--muted-foreground); white-space: nowrap; }
.badge { justify-self: center; }
.badge-inner { display: flex; align-items: center; justify-content: center; gap: 1px; width: 28px; height: 28px; border-radius: 999px; font-weight: 700; font-size: .85rem; }
.badge.warning .badge-inner { background: var(--warning-soft); color: var(--warning); }
.badge.danger .badge-inner { background: var(--danger-soft); color: var(--danger); }
.badge.muted .badge-inner { gap: 2px; width: auto; min-width: 28px; padding: 0 6px; background: var(--muted); color: var(--muted-foreground); font-weight: 600; }
.hints { margin: 0 0 12px; font-size: .85rem; }
.hints-link { display: inline-flex; align-items: center; gap: 6px; min-height: 32px; color: var(--muted-foreground); }
.hints-link:hover { color: var(--foreground); text-decoration: underline; }
.empty { display: block; text-align: center; color: var(--muted-foreground); font-size: .9rem; padding: 6px 0; }
.sheet { overflow: auto; overscroll-behavior: contain; max-height: 62svh; width: 100%; max-width: 720px; margin: 0 auto; padding: 4px calc(var(--device-inset-right) + 16px) 12px calc(var(--device-inset-left) + 16px); }
.warns { list-style: none; margin: 0 0 14px; padding: 0; display: grid; gap: 8px; }
.warns > li:not(.all-alerts) { display: flex; gap: 10px; padding: 10px 12px; border-radius: 10px; font-size: .92rem; }
.warns > li.warning { background: var(--warning-soft); }
.warns > li.warning > svg { color: var(--warning); }
.warns > li.danger { background: var(--danger-soft); }
.warns > li.danger > svg { color: var(--danger); }
.warns .detail { display: block; margin-top: 2px; font-size: .8rem; color: var(--muted-foreground); overflow-wrap: anywhere; }
.warns .items { margin: 4px 0 0; padding-left: 16px; list-style: disc; font-size: .8rem; overflow-wrap: anywhere; }
.all-alerts { text-align: right; font-size: .88rem; }
.act-warning { background: var(--warning); color: var(--background); }
.act-danger { background: var(--danger); color: white; }
.prices { display: flex; justify-content: space-between; gap: 6px 12px; flex-wrap: wrap; margin: 0 0 14px; font-size: .92rem; }
.prices-values { display: flex; gap: 12px; flex-wrap: wrap; font-variant-numeric: tabular-nums; font-weight: 600; }
.head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin-bottom: 4px; }
.head h2 { font-size: 1.05rem; font-weight: 650; margin: 0; }
.run { list-style: none; margin: 0; padding: 0; }
.run li + li { border-top: 1px solid var(--border); }
.run a { display: grid; grid-template-columns: minmax(0, 1fr) 84px 72px; gap: 12px; align-items: center; min-height: 44px; padding: 4px 0; color: inherit; }
.run a:hover .run-name { text-decoration: underline; }
.run-name { overflow-wrap: anywhere; }
.run-name small { color: var(--muted-foreground); margin-left: .35em; }
.run-bar { height: 6px; border-radius: 3px; background: var(--border); overflow: hidden; }
.run-bar i { display: block; height: 100%; min-width: 3px; border-radius: 3px; background: var(--muted-foreground); }
.run b { text-align: right; white-space: nowrap; font-weight: 600; font-variant-numeric: tabular-nums; }
.none { margin: 6px 0; color: var(--muted-foreground); }
.fresh { margin: 10px 0 0; font-size: .76rem; color: var(--muted-foreground); text-align: right; }
.fresh.bad { color: var(--danger); }
@media (max-width: 359px) { .figure b { font-size: .9rem; } .figure small { font-size: .68rem; } }
@media (min-width: 900px) { .figure b { font-size: 1.15rem; } .figures { column-gap: 24px; } }
</style>
