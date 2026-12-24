<script setup lang="ts">
import type { Binding } from './deviceFormModel'
import { computed, onUnmounted, ref, watch } from 'vue'
import { fetchSensorCheck } from '../api'
import { t } from '../i18n'
import { fmtPower } from '../lib/format'
import { directionText, invertFor } from './powerBinding'

// What the chosen power sensor says right now, in words ("2.4 kW, producing"),
// so a wrong sensor or a reversed sign is seen before saving.  For a device
// with one direction a newly chosen sensor's sign is set from its last week.
const props = defineProps<{ category: string, twoWay: boolean, binding: Binding | undefined }>()
const emit = defineEmits<{ 'update:binding': [value: Binding] }>()

const now = ref<number | null>(null)
const failed = ref(false)
const single = computed(() => props.binding?.entity)
const key = computed(() => [single.value, props.binding?.import_entity, props.binding?.export_entity].join('|'))
let seq = 0

/** *picked*: the sensor was just chosen (not: read from the file). */
async function check(picked: boolean) {
  const mine = ++seq
  const b = props.binding
  // An attribute or half a pair: nothing to compare with.
  const ids = b?.attribute ? [] : b?.entity ? [b.entity] : b?.import_entity && b.export_entity ? [b.import_entity, b.export_entity] : []
  if (!ids.length || ids.some(id => !/^[a-z_]+\.[a-z0-9_]+$/.test(id))) { now.value = null; failed.value = false; return }
  try {
    const got = await Promise.all(ids.map(fetchSensorCheck))
    if (mine !== seq) return
    const [one, other] = got.map(g => g.value_w)
    failed.value = got.some(g => g.value_w == null)
    now.value = failed.value ? null : (one! - (other ?? 0)) * (typeof b?.scale === 'number' ? b.scale : 1)
    if (picked && b?.entity) {
      const invert = invertFor(props.category, props.twoWay, got[0].mean_w)
      if (invert != null && invert !== !!b.invert_sign) setInvert(invert)
    }
  } catch { if (mine === seq) { now.value = null; failed.value = true } }
}
function setInvert(on: boolean) {
  const { invert_sign: _, ...rest } = props.binding ?? {}
  emit('update:binding', on ? { ...rest, invert_sign: true } : rest)
}
check(false)
let timer: ReturnType<typeof setTimeout> | undefined
watch(key, () => { clearTimeout(timer); timer = setTimeout(() => check(true), 400) })
const poll = setInterval(() => check(false), 15_000)
onUnmounted(() => { clearInterval(poll); clearTimeout(timer) })

// Solar power is used without its sign: nothing to ask.
const signed = computed(() => props.category !== 'pv')
const watts = computed(() => (now.value == null ? null : props.binding?.invert_sign && single.value ? -now.value : now.value))
const does = computed(() => (watts.value == null ? null : directionText(props.category, watts.value)))
const text = computed(() => (watts.value == null ? null
  : does.value ? t('settings.check.now', { power: fmtPower(Math.abs(watts.value)), does: does.value })
    
    : t(signed.value ? 'settings.check.idle' : 'settings.check.idleSolar', { power: fmtPower(Math.abs(watts.value)) })))
</script>

<template>
  <div v-if="text || failed" class="cfg-live" data-testid="power-check">
    <span v-if="text" :class="{ 'cfg-live-on': does }">{{ text }}</span>
    <span v-else class="cfg-live-none">{{ $t('settings.check.none') }}</span>
    <label v-if="single && signed" class="cfg-live-flip">
      <input type="checkbox" :checked="!!binding?.invert_sign" @change="setInvert(($event.target as HTMLInputElement).checked)" />
      {{ $t('settings.check.reversed') }}</label>
  </div>
</template>
