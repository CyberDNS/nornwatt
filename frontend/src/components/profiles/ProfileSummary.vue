<script setup lang="ts">
import { Settings } from '@lucide/vue'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import InfoHint from '../InfoHint.vue'
import { useSavingsProfiles } from '../../stores/savingsProfile'
import { fmtDateYear } from '../../lib/format'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'

// The profile the figures are compared with: what each device does in it and
// since when it has data.  Before that there are no figures for it.
const { shown } = useSavingsProfiles()
const day = fmtDateYear
const kindWord = computed(() => shown.value?.kind === 'builtin' ? t('savings.profiles.summary.builtin') : t('savings.profiles.summary.yours'))
</script>

<template>
  <div v-if="shown" id="profile" class="panel full" data-testid="savings-profile">
    <div class="profile-head">
      <h2>{{ $t('savings.profiles.summary.title', { name: backendText(shown.name) }) }} <InfoHint>
        <p>{{ $t('savings.profiles.summary.help.same') }}</p>
        <p>{{ $t('savings.profiles.summary.help.wear') }}</p>
      </InfoHint></h2>
      <RouterLink to="/settings/comparison-profiles" class="link-row-action" data-testid="savings-profile-manage">
        <Settings :size="14" /> {{ $t('savings.profiles.summary.manage') }}
      </RouterLink>
    </div>
    <p class="panel-hint profile-meta" data-testid="savings-profile-since">
      <template v-if="shown.pending">{{ $t('savings.profiles.summary.pending', { kind: kindWord }) }}</template>
      <template v-else-if="shown.since">{{ $t('savings.profiles.summary.since', { kind: kindWord, day: day(shown.since) }) }}</template>
      <template v-else>{{ $t('savings.profiles.summary.none', { kind: kindWord }) }}</template>
    </p>
    <ul class="profile-devices">
      <li v-for="d in shown.devices" :key="d.device_id" :data-testid="`savings-profile-device-${d.device_id}`">
        <span class="profile-device-name">{{ d.label }}</span>
        <span class="profile-device-text" :class="{ absent: d.setting === 'absent' }">{{ backendText(d.text) }}</span>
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
