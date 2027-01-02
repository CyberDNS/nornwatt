<script setup lang="ts">
import { computed } from 'vue'
import { tariffRow, useToday } from '../../composables/useToday'
import { usePowerFlow } from '../../composables/usePowerFlow'
import { injectStatus } from '../../composables/useStatus'
import { t } from '../../i18n'
import { fmt } from '../../lib/format'
import { fmtMoney } from '../../lib/money'
import InfoHint from '../InfoHint.vue'

// Today in the house: the energy since midnight and what it cost, the same
// figures as ever (/api/energy and today's cost of the savings).  They are
// always today: the savings range picked on the page does not change them.
const status = injectStatus()
const { categories } = usePowerFlow(status)
const { energy, tariffs, cost, selfSufficiency, loaded } = useToday()

const hasSolar = computed(() => categories.value.has('pv'))
const notMeasured = computed(() => loaded.value && energy.value == null)
const waiting = computed(() => (notMeasured.value ? t('savings.figure.notMeasured') : '—'))
const kwh = (v: number | null | undefined) => (v == null ? waiting.value : `${fmt(v, v < 10 ? 2 : 1)} kWh`)
const ownSolar = computed(() => (selfSufficiency.value == null ? waiting.value : `${fmt(selfSufficiency.value * 100, 0)} %`))
const costText = computed(() => (cost.value == null && notMeasured.value ? t('savings.figure.notMeasured') : fmtMoney(cost.value)))
const tariffRows = computed(() => tariffs.value.map(tr => ({ ...tr, ...tariffRow(tr) })))
</script>

<template>
  <section class="panel" :aria-label="$t('savings.today.aria')" data-testid="savings-today">
    <h2>{{ $t('savings.today.title') }} <InfoHint>{{ $t('savings.today.hint') }}</InfoHint></h2>
    <dl class="key-figures">
      <div data-testid="today-used">
        <dt>{{ $t('savings.today.used') }}</dt><dd :class="{ words: notMeasured }">{{ kwh(energy?.used) }}</dd>
      </div>
      <div data-testid="today-from-grid">
        <dt>{{ $t('savings.today.fromGrid') }}</dt><dd :class="{ words: notMeasured }">{{ kwh(energy?.imported) }}</dd>
      </div>
      <div data-testid="today-to-grid">
        <dt>{{ $t('savings.today.toGrid') }}</dt><dd :class="{ words: notMeasured }">{{ kwh(energy?.exported) }}</dd>
      </div>
      <div v-if="hasSolar" data-testid="today-solar">
        <dt>{{ $t('savings.today.solar') }}</dt><dd :class="{ words: notMeasured }">{{ kwh(energy?.solar) }}</dd>
      </div>
      <div v-if="hasSolar" data-testid="today-own-solar">
        <dt>{{ $t('savings.today.ownSolar') }} <InfoHint>{{ $t('savings.today.ownSolarHint') }}</InfoHint></dt>
        <dd :class="{ words: notMeasured }">{{ ownSolar }}</dd>
      </div>
      <div data-testid="today-cost">
        <dt>{{ $t('savings.today.cost') }}</dt><dd :class="{ words: notMeasured }">{{ costText }}</dd>
      </div>
    </dl>
    <div v-if="tariffs.length > 1" class="by-tariff" data-testid="today-tariffs">
      <p class="by-tariff-title">{{ $t('savings.today.byTariff') }}</p>
      <table class="tariff-table">
        <tbody>
          <tr v-for="tr in tariffRows" :key="tr.tariff_id">
            <th scope="row">
              {{ tr.title }}
              <span v-if="tr.sub" class="link-row-sub">{{ tr.sub }}</span>
            </th>
            <td>{{ kwh(tr.import_kwh) }}</td>
            <td>{{ fmtMoney(tr.cost) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.words { font-size: .95rem !important; font-weight: 500 !important; color: var(--muted-foreground); }
.by-tariff { margin-top: 16px; }
.by-tariff-title { margin: 0; color: var(--muted-foreground); font-size: .76rem; }
.tariff-table { width: 100%; margin-top: 4px; font-size: .9rem; font-variant-numeric: tabular-nums; }
.tariff-table th { text-align: left; font-weight: 600; padding: 3px 0; color: var(--foreground); }
.tariff-table th .link-row-sub { display: block; font-weight: 400; white-space: normal; }
.tariff-table td { text-align: right; padding: 3px 0 3px 14px; white-space: nowrap; vertical-align: top; }
</style>
