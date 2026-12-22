<script setup lang="ts">
import type { ThemeChoice } from '../composables/useTheme'
import { Monitor, Moon, Sun } from '@lucide/vue'
import { computed, ref } from 'vue'
import { Switch } from '@/components/ui/switch'
import { useTheme } from '../composables/useTheme'
import { t } from '../i18n'
import { haState, kioskModePreference, setKioskModePreference } from '../lib/homeassistant'

// Settings of the user interface.  Unlike the rest of Settings they are kept
// in this browser, so each phone, tablet and wall display has its own.
const { theme, setTheme } = useTheme()
const THEMES = computed<{ id: ThemeChoice, label: string, icon: typeof Sun }[]>(() => [
  { id: 'system', label: t('settings.interface.theme.system'), icon: Monitor },
  { id: 'light', label: t('settings.interface.theme.light'), icon: Sun },
  { id: 'dark', label: t('settings.interface.theme.dark'), icon: Moon },
])

const kiosk = ref(kioskModePreference())
function setKiosk(value: boolean) {
  kiosk.value = value
  setKioskModePreference(value)
}
</script>

<template>
  <div class="panel cfg-form">
    <p class="cfg-note">{{ $t('settings.interface.note') }}</p>

    <section>
      <h3>{{ $t('settings.interface.appearance') }}</h3>
      <div class="cfg-field">
        <span class="cfg-name">{{ $t('settings.interface.theme.label') }}</span>
        <div class="mt-1.5 inline-flex flex-wrap gap-1 rounded-lg border p-1" role="radiogroup" :aria-label="$t('settings.interface.theme.label')">
          <button
            v-for="t in THEMES" :key="t.id" type="button" role="radio" :aria-checked="theme === t.id"
            class="flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium transition-colors"
            :class="theme === t.id ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:bg-accent hover:text-foreground'"
            @click="setTheme(t.id)"
          >
            <component :is="t.icon" class="size-4" /> {{ t.label }}
          </button>
        </div>
        <div class="cfg-hint mt-1.5">{{ $t('settings.interface.theme.hint') }}</div>
      </div>
    </section>

    <section>
      <h3>Home Assistant</h3>
      <label class="flex max-w-2xl items-start gap-3">
        <Switch :model-value="kiosk" class="mt-0.5" data-testid="kiosk-switch" @update:model-value="setKiosk" />
        <span>
          <span class="cfg-name">{{ $t('settings.interface.kiosk.label') }}</span>
          <span class="cfg-hint block">
            {{ $t('settings.interface.kiosk.hint') }}
          </span>
          <span v-if="!haState.inHomeAssistant" class="cfg-hint mt-1 block">
            {{ $t('settings.interface.kiosk.notInHa') }}
          </span>
        </span>
      </label>
    </section>
  </div>
</template>
