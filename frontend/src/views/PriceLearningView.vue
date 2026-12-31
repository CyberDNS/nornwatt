<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import InfoHint from '../components/InfoHint.vue'
import PriceForecast from '../components/learned/PriceForecast.vue'
import { LEARNED_KINDS } from '../lib/learned'

// The page of a learned price forecast, opened from the Learning page: a
// price forecast belongs to no device, so it has a page of its own.
const route = useRoute()
const id = computed(() => String(route.params.id))
const about = computed(() => LEARNED_KINDS.find(k => k.id === 'price')!.about)
</script>

<template>
  <div>
    <div class="panel full" data-testid="price-learning">
      <h2>{{ $t('learning.title.price') }} <InfoHint>{{ about }}</InfoHint></h2>
      <PriceForecast :id="id" :key="id" />
    </div>
    <RouterLink class="btn btn-neutral" to="/learning">{{ $t('learning.view.backToLearning') }}</RouterLink>
  </div>
</template>
