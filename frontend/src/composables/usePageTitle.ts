// The title and breadcrumb of the current page, shown in the header.
// Routes give a fixed title (meta.title, read from the catalogue when it is
// shown); pages whose title depends on data (a car, a settings category) set
// it with usePageTitle().
import type { MaybeRefOrGetter } from 'vue'
import { onUnmounted, ref, toValue, watchEffect } from 'vue'

export interface Crumb {
  title: string
  to?: string
}

export const pageTitle = ref<string | null>(null)
export const pageCrumbs = ref<Crumb[]>([])
/** The sidebar item to highlight, for pages whose group depends on data (a device's category). */
export const pageNav = ref<string | null>(null)
/** The page whose title is shown. */
let current: symbol | null = null

export function usePageTitle(
  title: MaybeRefOrGetter<string | null | undefined>,
  crumbs: MaybeRefOrGetter<Crumb[]> = [],
  nav: MaybeRefOrGetter<string | null | undefined> = null,
): void {
  const owner = Symbol('page')
  watchEffect(() => {
    current = owner
    pageTitle.value = toValue(title) ?? null
    pageCrumbs.value = toValue(crumbs)
    pageNav.value = toValue(nav) ?? null
  })
  onUnmounted(() => {
    // The next page may have set its title already (it mounts before this one leaves).
    if (current !== owner) return
    pageTitle.value = null
    pageCrumbs.value = []
    pageNav.value = null
  })
}
