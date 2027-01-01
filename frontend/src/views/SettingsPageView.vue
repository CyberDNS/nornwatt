<script setup lang="ts">
import type { Ref } from 'vue'
import { computed, inject, provide, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { Notice } from '../config/notice'
import { usePageTitle } from '../composables/usePageTitle'
import { injectRefresh, injectStatus } from '../composables/useStatus'
import BackupPanel from '../components/backup/BackupPanel.vue'
import ProfileEditor from '../components/profiles/ProfileEditor.vue'
import CalendarsPanel from '../config/CalendarsPanel.vue'
import CollectionPanel from '../config/CollectionPanel.vue'
import ConnectionsPanel from '../config/ConnectionsPanel.vue'
import EnergyDashboardPanel from '../config/EnergyDashboardPanel.vue'
import DevicesPanel from '../config/DevicesPanel.vue'
import InterfacePanel from '../config/InterfacePanel.vue'
import OnlineServicesPanel from '../config/OnlineServicesPanel.vue'
import SecretsPanel from '../config/SecretsPanel.vue'
import SectionForm from '../config/SectionForm.vue'
import SettingsTabs from '../config/SettingsTabs.vue'
import TextPanel from '../config/TextPanel.vue'
import { EXPERT_PAGE, FOCUS_FIELD } from '../config/fields/scope'
import { settingsEntry, settingsPage, settingsTabs } from '../settings'
import { configRevision } from '../stores/configState'
import { t } from '../i18n'

// One settings category.  Changes are checked, written to config.yaml and
// applied without a restart.
const route = useRoute()
const router = useRouter()
const page = computed(() => settingsPage(String(route.params.page)))
// An unknown category (old link, typo): back to the list.
watch(page, (p) => { if (!p) router.replace('/settings') }, { immediate: true })

// Pages that belong together share the title of their entry in the list.
const entry = computed(() => (page.value ? settingsEntry(page.value) : undefined))
const tabs = computed(() => (page.value ? settingsTabs(page.value) : []))
provide(FOCUS_FIELD, computed(() => (typeof route.query.field === 'string' ? route.query.field : null)))
provide(EXPERT_PAGE, computed(() => page.value?.group === 'expert'))

const parent = computed(() => settingsPage(page.value?.parent))
usePageTitle(() => entry.value?.title, () => [{ title: t('settings.title'), to: '/settings' },
  ...(parent.value ? [{ title: parent.value.title, to: `/settings/${parent.value.id}` }] : [])])

const notice = inject('settingsNotice') as Ref<Notice | null>
const refreshStatus = injectRefresh()
const status = injectStatus()
// Saved, but not running yet: config.yaml still has problems (listed in the banner).
const waiting = computed(() => status.value?.configuration?.state === 'configuration_needed')

async function onNotice(message: Notice | null) {
  notice.value = message
  if (message) {
    configRevision.value++
    await refreshStatus()
  }
}
const noticeText = computed(() => {
  if (!notice.value) return null
  if (!waiting.value) return t('settings.notice.done', { text: notice.value.applied })
  return t('settings.notice.waiting', { text: notice.value.saved })
})
</script>

<template>
  <template v-if="page">
    <div v-if="noticeText" class="cfg-notice" :class="{ 'cfg-notice-wait': waiting }" role="status">
      {{ noticeText }}
    </div>

    <SettingsTabs v-if="tabs.length" :tabs="tabs" :current="page.id" :label="entry?.title ?? ''" />

    <DevicesPanel v-if="page.panel === 'devices'" @notice="onNotice" />
    <CollectionPanel v-else-if="page.panel === 'collection'" :key="page.id" :name="page.id as 'tariffs' | 'forecasts'" @notice="onNotice" />
    <EnergyDashboardPanel v-else-if="page.panel === 'dashboard'" @notice="onNotice" />
    <ConnectionsPanel v-else-if="page.panel === 'connections'" @notice="onNotice" />
    <SecretsPanel v-else-if="page.panel === 'secrets'" @notice="onNotice" />
    <InterfacePanel v-else-if="page.panel === 'interface'" />
    <TextPanel v-else-if="page.panel === 'text'" @notice="onNotice" />
    <BackupPanel v-else-if="page.panel === 'backup'" />
    <OnlineServicesPanel v-else-if="page.panel === 'online'" />
    <ProfileEditor v-else-if="page.panel === 'profiles'" />
    <CalendarsPanel v-else-if="page.panel === 'calendars'" @notice="onNotice" />
    <template v-else>
      <SectionForm v-for="s in page.sections" :key="s" :name="s" @notice="onNotice" />
    </template>
  </template>
</template>
