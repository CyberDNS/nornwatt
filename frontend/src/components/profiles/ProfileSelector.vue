<script setup lang="ts">
import { computed } from 'vue'
import { useSavingsProfiles } from '../../stores/savingsProfile'
import { backendText } from '../../i18n/backend'

// Which comparison profile the savings figures are shown against.  Only a
// view: every profile is recorded all the time.  Kept in this browser.
withDefaults(defineProps<{ compact?: boolean }>(), { compact: false })
const { list, shown, choose } = useSavingsProfiles()
const users = computed(() => list.value?.profiles.filter(p => p.kind === 'user') ?? [])
const builtins = computed(() => list.value?.profiles.filter(p => p.kind === 'builtin') ?? [])
function pick(value: string) {
  const id = Number(value)
  choose(id === list.value?.default ? null : id)
}
</script>

<template>
  <label v-if="shown" class="profile-select" :class="{ compact }" data-testid="profile-selector">
    <span class="profile-select-label">{{ $t('savings.profiles.comparedWith') }}</span>
    <select :value="shown.id" :aria-label="$t('savings.profiles.comparedWith')" @change="pick(($event.target as HTMLSelectElement).value)">
      <optgroup v-if="users.length" :label="$t('savings.profiles.yourProfiles')">
        <option v-for="p in users" :key="p.id" :value="p.id">{{ backendText(p.name) }}</option>
      </optgroup>
      <optgroup v-if="builtins.length" :label="$t('savings.profiles.builtinLevels')">
        <option v-for="p in builtins" :key="p.id" :value="p.id">{{ backendText(p.name) }}</option>
      </optgroup>
    </select>
  </label>
</template>

<style scoped>
.profile-select { display: inline-flex; align-items: center; gap: 8px; min-width: 0; }
.profile-select-label { font-size: .78rem; color: var(--muted-foreground); white-space: nowrap; }
.profile-select select { font: inherit; font-size: .82rem; font-weight: 600; padding: 4px 26px 4px 10px;
  border-radius: 16px; border: 1px solid var(--border); background-color: var(--card); color: var(--foreground);
  max-width: 260px; min-width: 0; text-overflow: ellipsis; }
.profile-select select:focus-visible { outline: 2px solid var(--ring); outline-offset: 1px; }
.compact .profile-select-label { display: none; }
@media (min-width: 640px) { .compact .profile-select-label { display: inline; } }
@media (max-width: 639px) { .compact select { max-width: 11rem; } }
</style>
