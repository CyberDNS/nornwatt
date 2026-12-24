<script setup lang="ts">
// One card of the device page: what is set in a line, the fields on request.
defineProps<{ title: string, summary?: string, name: string }>()
const open = defineModel<boolean>('open', { default: false })
</script>

<template>
  <section class="panel cfg-sec" :class="{ open }" :data-testid="'section-' + name">
    <button type="button" class="cfg-sec-head" :aria-expanded="open" @click="open = !open">
      <h3>{{ title }}</h3>
      <span class="cfg-sec-sum">{{ open ? '' : summary }}</span>
      <span class="cfg-sec-act">{{ open ? $t('settings.actions.close') : $t('settings.actions.change') }}</span>
    </button>
    <div v-if="open" class="cfg-sec-body"><slot /></div>
  </section>
</template>
