<script setup lang="ts">
import { ChevronRight } from '@lucide/vue'
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { SidebarTrigger } from '@/components/ui/sidebar'
import { pageCrumbs, pageTitle } from '@/composables/usePageTitle'
import { planning } from '@/stores/status'
import ProfileSelector from '@/components/profiles/ProfileSelector.vue'

const route = useRoute()
const title = computed(() => pageTitle.value ?? route.meta.title?.() ?? '')
// The comparison profile of the savings figures, on the pages that show them.
const withProfile = computed(() => Boolean(route.meta.profile))
</script>

<template>
  <!-- The title comes first: on a narrow screen the chooser of the savings
       comparison wraps to a second row below it rather than cutting it off. -->
  <header
    class="bg-background/85 sticky top-0 z-20 flex min-h-13 flex-wrap items-center gap-x-2 gap-y-1 border-b px-3 pt-[var(--device-inset-top)] backdrop-blur md:px-5"
    :class="{ 'pb-1.5 sm:pb-0': withProfile }"
  >
    <div class="flex min-h-13 max-w-full min-w-0 items-center gap-2">
      <SidebarTrigger class="text-muted-foreground -ml-1 shrink-0 md:hidden" />
      <nav class="flex min-w-0 items-center gap-1.5" :aria-label="$t('shell.header.breadcrumb')">
        <template v-for="crumb in pageCrumbs" :key="crumb.title">
          <RouterLink
            v-if="crumb.to" :to="crumb.to"
            class="text-muted-foreground hover:text-foreground hidden shrink-0 text-sm font-medium sm:inline"
          >
            {{ crumb.title }}
          </RouterLink>
          <span v-else class="text-muted-foreground hidden shrink-0 text-sm sm:inline">{{ crumb.title }}</span>
          <ChevronRight class="text-muted-foreground/60 hidden size-3.5 shrink-0 sm:inline" />
        </template>
        <h1 class="min-w-0 text-base leading-snug font-semibold tracking-tight break-words" data-testid="page-title">{{ title }}</h1>
      </nav>
    </div>
    <div class="ml-auto flex max-w-full min-w-0 items-center gap-2">
      <ProfileSelector v-if="withProfile" compact class="min-w-0" />
      <transition name="fade">
        <span v-if="planning" class="plan-busy shrink-0" role="status">
          <span class="spinner" /> <span class="hidden sm:inline">{{ $t('shell.header.recalculating') }}</span><span class="sm:hidden">{{ $t('shell.header.planning') }}</span>
        </span>
      </transition>
    </div>
  </header>
</template>
