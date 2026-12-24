<script setup lang="ts">
import type { TradeLevel } from '../tradeLevels'
import { computed, inject, ref } from 'vue'
import NumberInput from '../../components/NumberInput.vue'
import { t } from '../../i18n'
import { fmtPricePerKwh } from '../../lib/money'
import { levelOf, levelValue } from '../tradeLevels'
import { useConfig } from '../useConfig'
import { FORM_SCOPE } from './scope'

// How much a battery must earn with grid power bought to use later: three
// levels, or an own value (trade_margin_per_kwh).
const props = withDefaults(defineProps<{ modelValue?: unknown, ariaLabel?: string | null }>(), { modelValue: undefined, ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: number | undefined] }>()

const cfg = useConfig()
const scope = inject(FORM_SCOPE, null)
const scale = computed(() => Number(cfg.schema.value?.money_scale ?? 1))
const wearKnown = computed(() => typeof scope?.lookup('purchase_price') === 'number' && typeof scope?.lookup('cycle_life') === 'number')
const typing = ref(false)
const level = computed<TradeLevel>(() => (typing.value ? 'own' : levelOf(props.modelValue, wearKnown.value, scale.value)))
const LEVELS: TradeLevel[] = ['careful', 'balanced', 'maximum', 'own']

function pick(l: TradeLevel) {
  typing.value = l === 'own'
  emit('update:modelValue', l === 'own'
    ? (typeof props.modelValue === 'number' ? props.modelValue : levelValue('balanced', scale.value))
    : levelValue(l, scale.value))
}
const hint = (l: TradeLevel) => (l === 'own' ? '' : t(`settings.trade.${l}Hint`, { price: fmtPricePerKwh(levelValue(l, scale.value)) }))
const number = computed(() => (typeof props.modelValue === 'number' ? props.modelValue : null))
</script>

<template>
  <div class="cfg-options" role="radiogroup" :aria-label="ariaLabel ?? undefined" data-testid="trade-levels">
    <button v-for="l in LEVELS" :key="l" type="button" role="radio" :aria-checked="level === l" class="cfg-option" @click="pick(l)">
      <span class="cfg-option-name">{{ $t(`settings.trade.${l}`) }}</span>
      <span v-if="hint(l)" class="cfg-hint">{{ hint(l) }}</span>
    </button>
    <NumberInput v-if="level === 'own'" :model-value="number" :aria-label="$t('settings.trade.own')" @update:model-value="emit('update:modelValue', $event ?? undefined)" />
  </div>
</template>
