<script setup lang="ts">
// What the plan changes next (lib/comingNext), in time order: when, which
// device (a link to its page), what changes, and why in a popover.  The
// default slot says why there is nothing; *whose*: whose page has the whole
// plan when there are more changes than shown.
import type { Upcoming } from '../../lib/comingNext'
import { Info } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { RouterLink } from 'vue-router'
import { COMING_HOURS } from '../../lib/comingNext'
import { fmtWhen } from '../../lib/format'

withDefaults(defineProps<{ items: Upcoming[], more: number, now: Date, loaded: boolean, whose?: string }>(),
  { whose: 'each device\'s' })
</script>

<template>
  <ol v-if="items.length" class="coming">
    <li v-for="c in items" :key="c.deviceId + c.at.toISOString()" data-testid="coming-item">
      <span class="coming-when">{{ fmtWhen(c.at, now) }}</span>
      <span class="coming-what">
        <RouterLink :to="c.to" class="coming-device">{{ c.label }}</RouterLink>
        {{ c.text }}
      </span>
      <PopoverRoot v-if="c.reason">
        <PopoverTrigger class="ctrl-why" aria-label="Why?" title="Why?" data-testid="coming-why">
          <Info :size="15" />
        </PopoverTrigger>
        <PopoverPortal>
          <PopoverContent side="bottom" align="end" :side-offset="4" class="ctrl-reason">
            {{ c.reason }}
          </PopoverContent>
        </PopoverPortal>
      </PopoverRoot>
    </li>
  </ol>
  <p v-else-if="loaded" class="panel-hint" style="margin:0" data-testid="coming-none">
    <slot />
  </p>
  <p v-if="more" class="panel-hint coming-more" data-testid="coming-more">
    {{ more }} more in the next {{ COMING_HOURS }} hours: {{ whose }} page has its whole plan.
  </p>
</template>

<style scoped>
.coming { list-style: none; margin: 0; padding: 0; }
.coming li { display: flex; align-items: baseline; gap: 10px; padding: 6px 0; border-top: 1px solid var(--border); font-size: .86rem; }
.coming li:first-child { border-top: none; }
.coming-when { flex: 0 0 7.5em; color: var(--muted-foreground); font-variant-numeric: tabular-nums; }
.coming-what { flex: 1; min-width: 0; }
.coming-device { font-weight: 600; margin-right: 2px; }
.coming .ctrl-why { align-self: center; }
.coming-more { margin: 6px 0 0; }
</style>
