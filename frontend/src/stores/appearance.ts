// The palette and the configured colours as the server last sent them, and
// the colours of the groups and devices they give in the current theme
// (lib/colors resolves them).  One shared copy for every chart and swatch.
import type { Appearance, Configured, Resolver } from '../lib/colors'
import { computed, ref } from 'vue'
import { fetchAppearance } from '../api'
import { isDark } from '../composables/useTheme'
import { chartColors as chartColorsOf, groupVariables as groupVariablesOf, resolve, TOKEN } from '../lib/colors'

/** The palette and the configured colours, as the server last sent them. */
export const appearance = ref<Appearance | null>(null)

function token(name: string, fallback: string): string {
  if (typeof document === 'undefined') return fallback
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback
}

const current = computed(() => resolve(appearance.value, isDark.value, (key) => {
  void isDark.value
  return token(...TOKEN[key])
}))

/** The colours of the groups and devices now.  A computed that draws with
 *  them re-runs when the theme or a configured colour changes. */
export function colours(): Resolver {
  return current.value
}

let loading: Promise<void> | null = null
/** Loads the palette and the configured colours (once; again with *force*). */
export function loadAppearance(force = false): Promise<void> {
  if (loading && !force) return loading
  loading = (async () => {
    try {
      appearance.value = await fetchAppearance()
    } catch {
      loading = null   // try again on the next call
    }
  })()
  return loading
}

/** The configured colours of a status (`appearance`): a change made on
 *  another display shows here without a reload. */
export function setConfigured(configured: Configured | null | undefined): void {
  if (!configured || !appearance.value) return
  if (JSON.stringify(configured) === JSON.stringify(appearance.value.configured)) return
  appearance.value = { ...appearance.value, configured }
}

/** The group colours now, as CSS variables (--group-solar …). */
export const groupVariables = (): Record<string, string> => groupVariablesOf(colours())

/** The colours a chart draws with now (lib/colors chartColors). */
export const chartColors = (): Record<string, string> => chartColorsOf(colours())
