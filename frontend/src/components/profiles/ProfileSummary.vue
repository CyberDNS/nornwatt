<script setup lang="ts">
import { Settings } from '@lucide/vue'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import InfoHint from '../InfoHint.vue'
import { useSavingsProfiles } from '../../lib/savingsProfile'

// The profile the figures are compared with: what each device does in it and
// since when it has data.  Before that there are no figures for it.
const { shown } = useSavingsProfiles()
const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
const kindWord = computed(() => shown.value?.kind === 'builtin' ? 'Built-in level' : 'Your profile')
</script>

<template>
  <div v-if="shown" id="profile" class="panel full" data-testid="savings-profile">
    <div class="profile-head">
      <h2>Compared with: {{ shown.name }} <InfoHint>
        <p>The same house, load, PV and prices, with the devices as listed: each on its own, without Nornwatt. Every profile is recorded all the time; choosing one only changes the view.</p>
        <p>Battery wear counts in both houses. Stored energy is costed when it is used.</p>
      </InfoHint></h2>
      <RouterLink to="/settings/comparison-profiles" class="link-row-action" data-testid="savings-profile-manage">
        <Settings :size="14" /> Manage profiles
      </RouterLink>
    </div>
    <p class="panel-hint profile-meta" data-testid="savings-profile-since">
      {{ kindWord }} ·
      <template v-if="shown.pending">being filled from the measurements of the last days…</template>
      <template v-else-if="shown.since">data since {{ day(shown.since) }}; no data for this profile before</template>
      <template v-else>no data yet</template>
    </p>
    <ul class="profile-devices">
      <li v-for="d in shown.devices" :key="d.device_id" :data-testid="`savings-profile-device-${d.device_id}`">
        <span class="profile-device-name">{{ d.label }}</span>
        <span class="profile-device-text" :class="{ absent: d.setting === 'absent' }">{{ d.text }}</span>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.profile-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.profile-head h2 { margin-bottom: 0; }
.profile-meta { margin: 6px 0 10px; }
.profile-devices { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; }
.profile-devices li { display: grid; grid-template-columns: minmax(8em, 14em) minmax(0, 1fr); gap: 4px 14px;
  padding: 7px 0; border-top: 1px solid var(--border); font-size: .86rem; }
.profile-device-name { font-weight: 600; }
.profile-device-text { color: var(--muted-foreground); }
.profile-device-text.absent { font-style: italic; }
@media (max-width: 640px) { .profile-devices li { grid-template-columns: minmax(0, 1fr); } }
</style>
