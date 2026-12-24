<script setup lang="ts">
import { computed } from 'vue'
import { t } from '../i18n'
import ConnectionCard from './ConnectionCard.vue'
import { connectionOf } from './connectionNeeds'
import type { Notice } from './notice'
import { useConfig } from './useConfig'

// Settings → Connections: one card per system Nornwatt talks to, with its
// state first.  The form opens on request: most installations need none.
defineEmits<{ notice: [message: Notice | null] }>()

const cfg = useConfig()
const section = computed(() => cfg.schema.value!.sections.find(s => s.name === 'backends')!)
const names = computed(() => Object.keys(section.value.fields) as ('homeassistant' | 'mqtt' | 'ocpp')[])

// The devices that cannot work without the connection.
function neededBy(name: string): string[] {
  return (cfg.file.value?.devices ?? [])
    .filter(d => connectionOf(d.type, d.settings as Record<string, unknown> | undefined) === name).map(d => d.label || d.id)
}
</script>

<template>
  <ConnectionCard v-for="name in names" :key="name" :name="name" :spec="section.fields[name]"
                  :title="t(`settings.connections.${name}.title`)" :hint="t(`settings.connections.${name}.hint`)"
                  :needed-by="neededBy(name)" @notice="$emit('notice', $event)" />
</template>
