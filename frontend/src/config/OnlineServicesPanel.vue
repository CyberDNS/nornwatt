<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ExternalLink } from '@lucide/vue'
import type { OnlineService } from '../api'
import { fetchOnlineServices, readableError } from '../api'
import AnswerLine from '../components/AnswerLine.vue'
import type { Answer } from '../lib/answer'
import { fmt } from '../lib/format'
import { contactText, oftenText, purposeText, sentText, settingLink, settingText } from '../lib/onlineServices'
import { configRevision } from '../stores/configState'
import { t } from '../i18n'

// Settings → Online services: one card per online service the running
// configuration contacts, with what each setting sends it.  Read-only: a
// service is turned off on the page of the setting that uses it.
const services = ref<OnlineService[] | null>(null)
const error = ref<string | null>(null)
const now = ref(new Date())

async function load() {
  try {
    services.value = (await fetchOnlineServices()).services
    error.value = null
  } catch (e) {
    error.value = readableError(e)
  }
  now.value = new Date()
}

// The last contacts change while the page is open.
let timer: ReturnType<typeof setInterval> | undefined
onMounted(() => { void load(); timer = setInterval(load, 60_000) })
onUnmounted(() => clearInterval(timer))
watch(configRevision, () => { void load() })

const answer = computed<Answer | null>(() => {
  if (!services.value) return null
  const n = services.value.length
  return n
    ? { tone: 'ok', parts: [t('settings.online.answer.some', { n: fmt(n) }, n)] }
    : { tone: 'ok', parts: [t('settings.online.answer.none')] }
})
</script>

<template>
  <p v-if="error" class="cfg-conn-missing" role="alert">{{ $t('settings.online.loadFailed', { error }) }}</p>
  <p v-else-if="!services" class="cfg-note">{{ $t('settings.loading') }}</p>
  <template v-else>
    <AnswerLine v-if="answer" :answer="answer" />
    <p class="cfg-note online-intro">{{ $t('settings.online.intro') }}</p>

    <section v-for="s in services" :key="s.id" class="panel cfg-conn online-service" :aria-labelledby="'online-' + s.id"
             :data-testid="'online-' + s.id">
      <div class="cfg-conn-text">
        <h2 :id="'online-' + s.id">
          <a :href="s.url" target="_blank" rel="noopener noreferrer" class="online-name"
             :aria-label="$t('settings.online.website', { name: s.name })">{{ s.name }}<ExternalLink :size="14" aria-hidden="true" /></a>
        </h2>
        <span class="cfg-conn-state" :class="'is-' + contactText(s.last_contact, now).tone" data-testid="online-contact">
          {{ contactText(s.last_contact, now).text }}</span>
      </div>

      <div v-for="(use, i) in s.uses" :key="i" class="online-use" data-testid="online-use">
        <RouterLink :to="settingLink(use)" class="online-setting">{{ settingText(use) }} ›</RouterLink>
        <dl class="online-facts">
          <dt>{{ $t('settings.online.usedFor') }}</dt>
          <dd>{{ purposeText(use) }}</dd>
          <dt>{{ $t('settings.online.receives') }}</dt>
          <dd>
            <ul class="online-sends">
              <li v-for="(sent, j) in use.sends" :key="j">{{ sentText(sent) }}</li>
            </ul>
          </dd>
          <dt>{{ $t('settings.online.howOften') }}</dt>
          <dd>{{ oftenText(use.often) }}</dd>
        </dl>
      </div>
    </section>
  </template>
</template>

<style scoped>
.online-intro { margin: 0 0 12px; }
.online-name { display: inline-flex; align-items: center; gap: 4px; color: inherit; }
.online-name:hover, .online-name:focus-visible { color: var(--primary); }
.online-use { border-top: 1px solid var(--border); padding-top: 10px; display: flex; flex-direction: column; gap: 6px; }
.online-setting { font-size: .88rem; font-weight: 600; color: var(--primary); align-self: flex-start; min-height: 24px; }
.online-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 4px 14px; margin: 0; font-size: .86rem; }
.online-facts dt { color: var(--muted-foreground); }
.online-facts dd { margin: 0; overflow-wrap: anywhere; }
.online-sends { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 2px; }
@media (max-width: 480px) {
  .online-facts { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .online-facts dd { margin-bottom: 6px; }
}
</style>
