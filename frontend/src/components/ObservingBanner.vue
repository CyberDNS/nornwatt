<script setup lang="ts">
import { Eye } from '@lucide/vue'
import { computed, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import { useProjectedSavings } from '../composables/useProjectedSavings'
import { injectStatus } from '../composables/useStatus'
import { fmtMoney } from '../lib/money'

// Home, while every device Nornwatt can control is only observed
// (issue #134): what it would have saved so far with control.
const status = injectStatus()
const { projected, load } = useProjectedSavings()
onMounted(load)

const modes = computed(() => Object.values(status.value?.control ?? {}))
const allObserved = computed(() => modes.value.length > 0 && modes.value.every(m => m === 'observe'))
const saving = computed(() => projected.value?.all_time.real ?? null)
</script>

<template>
  <section v-if="allObserved" class="panel full observing" data-testid="observing-banner">
    <Eye class="size-5 shrink-0" />
    <div class="min-w-0 flex-1">
      <span class="font-medium">{{ $t('shell.observing.title') }}</span>
      {{ $t('shell.observing.body') }}
      <template v-if="saving != null">
<<<<<<< cec50a7149d719610886d69e328f0d9cbe6d520f
        Projected saving so far: <b data-testid="observing-saving">{{ fmtMoney(saving) }}</b> (simulated).
=======
        <i18n-t keypath="shell.observing.projected" scope="global">
          <template #amount><b data-testid="observing-saving">{{ fmtEur(saving) }}</b></template>
        </i18n-t>
>>>>>>> 3106397e4733e80c54e7d276973a9a23d43c6bbe
      </template>
      <template v-else>{{ $t('shell.observing.waiting') }}</template>
    </div>
    <RouterLink to="/devices" class="section-link">{{ $t('shell.observing.switchOn') }}</RouterLink>
  </section>
</template>

<style scoped>
.observing { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem; font-size: .875rem; }
</style>
