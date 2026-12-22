<script setup lang="ts">
import type { ParamSpec } from '../../api'
import type { Appearance, Swatch } from '../../lib/colors'
import { Check } from '@lucide/vue'
import { computed, onMounted } from 'vue'
import { isDark } from '../../composables/useTheme'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'
import { resolve } from '../../lib/colors'
import { appearance, loadAppearance } from '../../stores/appearance'

// A colour of the palette (core/appearance), picked from its swatches: a
// group's in Settings → Colours, a device's own in its form.  The file keeps
// the swatch's name; no value is the default (a group's default swatch, or
// "Automatic" for a device: see lib/colors).
const props = withDefaults(defineProps<{
  spec: ParamSpec
  modelValue?: string | null
  /** The device being edited (its automatic colour is shown). */
  selfId?: string
  ariaLabel?: string | null
}>(), { modelValue: undefined, selfId: '', ariaLabel: null })
const emit = defineEmits<{ 'update:modelValue': [value: string | undefined] }>()

onMounted(() => loadAppearance())

const palette = computed<Swatch[]>(() => appearance.value?.palette ?? [])
const automatic = computed(() => !!props.spec.automatic)
const fallback = computed<string | null>(() => (typeof props.spec.default === 'string' ? props.spec.default : null))
const label = (name: string | null | undefined) => backendText(palette.value.find(s => s.name === name)?.label ?? name ?? '')
/** A swatch's name, marked when it is the group's default. */
const swatchTitle = (s: Swatch) => (!automatic.value && s.name === fallback.value
  ? t('settings.field.withDefault', { label: backendText(s.label) }) : backendText(s.label))
const hex = (name: string | null | undefined, dark = isDark.value) => {
  const s = palette.value.find(x => x.name === name)
  return s ? (dark ? s.dark : s.light) : null
}

/** What a device without a colour of its own would get now. */
const autoSwatch = computed(() => {
  const a = appearance.value
  if (!automatic.value || !a || !props.selfId) return null
  const mine: Appearance = { ...a, configured: { ...a.configured,
    devices: a.configured.devices.map(d => (d.id === props.selfId ? { ...d, color: null } : d)) } }
  return resolve(mine, isDark.value).deviceSwatch(props.selfId)
})

const chosen = computed(() => (props.modelValue && palette.value.some(s => s.name === props.modelValue) ? props.modelValue : null))
/** The swatch that is drawn: the chosen one, else the default / automatic one. */
const shown = computed(() => chosen.value ?? (automatic.value ? autoSwatch.value : fallback.value))
function pick(name: string | null) {
  // The default swatch of a group is stored as no value: it follows the default.
  emit('update:modelValue', name == null || (!automatic.value && name === fallback.value) ? undefined : name)
}
</script>

<template>
  <div class="swatch-field" data-testid="swatch-picker">
    <div class="swatch-row" role="radiogroup" :aria-label="ariaLabel ?? (spec.label ? backendText(spec.label) : $t('settings.device.colour'))">
      <button
        v-if="automatic" type="button" role="radio" :aria-checked="!chosen" class="swatch-auto" :class="{ on: !chosen }"
        :title="autoSwatch ? $t('settings.swatch.automaticNow', { name: label(autoSwatch) }) : $t('settings.swatch.automatic')" data-swatch="auto" @click="pick(null)"
      >
        <span class="swatch-dot auto" :style="{ background: hex(autoSwatch) ?? undefined }" />{{ $t('settings.swatch.automatic') }}
      </button>
      <button
        v-for="s in palette" :key="s.name" type="button" role="radio" :aria-checked="shown === s.name && (!!chosen || !automatic)"
        :aria-label="swatchTitle(s)" :title="swatchTitle(s)"
        class="swatch" :class="{ on: chosen === s.name || (!chosen && !automatic && s.name === fallback) }" :data-swatch="s.name"
        :style="{ background: isDark ? s.dark : s.light }" @click="pick(s.name)"
      >
        <Check v-if="chosen === s.name || (!chosen && !automatic && s.name === fallback)" :size="14" aria-hidden="true" />
        <span v-if="!automatic && s.name === fallback" class="swatch-default">{{ $t('settings.swatch.default') }}</span>
      </button>
    </div>

    <!-- The colour in both themes, as a line over bars. -->
    <span v-if="!automatic || chosen" class="swatch-preview" aria-hidden="true">
      <svg v-for="dark in [false, true]" :key="String(dark)" viewBox="0 0 40 20" :class="dark ? 'dark-tile' : 'light-tile'">
        <rect x="4" y="11" width="6" height="7" rx="1" :fill="hex(shown, dark) ?? 'none'" opacity=".55" />
        <rect x="13" y="7" width="6" height="11" rx="1" :fill="hex(shown, dark) ?? 'none'" opacity=".55" />
        <rect x="22" y="9" width="6" height="9" rx="1" :fill="hex(shown, dark) ?? 'none'" opacity=".55" />
        <polyline points="3,12 12,6 21,9 30,4 37,7" fill="none" :stroke="hex(shown, dark) ?? 'none'" stroke-width="2" />
      </svg>
    </span>
    <button v-if="chosen && !automatic" type="button" class="swatch-reset" data-testid="swatch-default" @click="pick(null)">
      {{ $t('settings.swatch.default') }}
    </button>
  </div>
</template>

<style scoped>
.swatch-field { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-top: 4px; }
.swatch-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding-bottom: 12px; }
.swatch {
  position: relative; width: 26px; height: 26px; border-radius: 50%; border: 2px solid transparent;
  display: inline-flex; align-items: center; justify-content: center; color: #fff; cursor: pointer;
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--foreground) 12%, transparent);
}
.swatch.on { box-shadow: 0 0 0 2px var(--card), 0 0 0 4px var(--foreground); }
.swatch:focus-visible { outline: 2px solid var(--ring); outline-offset: 3px; }
.swatch-default {
  position: absolute; top: 100%; left: 50%; transform: translateX(-50%); margin-top: 2px;
  font-size: .62rem; color: var(--muted-foreground); white-space: nowrap; pointer-events: none;
}
.swatch-auto {
  display: inline-flex; align-items: center; gap: 6px; height: 28px; padding: 0 10px 0 6px; border-radius: 999px;
  border: 1px solid var(--border); font-size: .82rem; color: var(--muted-foreground); cursor: pointer; margin-right: 4px;
}
.swatch-auto.on { border-color: var(--foreground); color: var(--foreground); font-weight: 600; }
.swatch-dot { width: 16px; height: 16px; border-radius: 50%; flex: none; background: var(--muted); }
.swatch-dot.auto { outline: 1.5px dashed var(--muted-foreground); outline-offset: 1.5px; }
.swatch-preview { display: inline-flex; gap: 4px; }
.swatch-preview svg { width: 40px; height: 20px; border-radius: 4px; border: 1px solid var(--border); }
.swatch-preview .light-tile { background: #ffffff; }
.swatch-preview .dark-tile { background: #1b2336; }
.swatch-reset { font-size: .8rem; color: var(--muted-foreground); text-decoration: underline; cursor: pointer; }
.swatch-reset:hover { color: var(--foreground); }
</style>

