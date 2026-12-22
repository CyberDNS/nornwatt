<script setup lang="ts">
import type { OptionSpec, ProfileOptionDevice, SavingsProfile } from '../../lib/savingsProfile'
import { computed, reactive, ref } from 'vue'
import { createSavingsProfile, deleteSavingsProfile, readableError } from '../../api'
import { applies } from '../../config/fields/when'
import { useSavingsProfiles } from '../../stores/savingsProfile'
import { fmt, fmtDateYear } from '../../lib/format'
import { t } from '../../i18n'
import { backendText } from '../../i18n/backend'

// Creating and deleting comparison profiles.  A profile cannot be changed
// once saved (its figures would no longer mean what they meant): "changing"
// one saves a copy as a new profile, and the old one keeps its history until
// it is deleted.  Built-in levels follow the devices and cannot be deleted.
//
// What each device can do in a profile comes from the server as config UI
// field specs (the first field is the choice); they are shown with the config
// UI's form, so help, defaults and fields that belong to one option work as
// in the settings.
const { list, chosen, choose, reload } = useSavingsProfiles()

const users = computed(() => list.value?.profiles.filter(p => p.kind === 'user') ?? [])
const builtins = computed(() => list.value?.profiles.filter(p => p.kind === 'builtin') ?? [])
const full = computed(() => list.value != null && users.value.length >= list.value.max_user_profiles)
const day = (iso: string | null) => (iso ? fmtDateYear(iso) : '—')
/** A profile's line under its name: whose it is, its sensor id and its data. */
const rowText = (p: SavingsProfile) => t('savings.profiles.editor.row', {
  kind: p.kind === 'builtin' ? t('savings.profiles.editor.builtin') : t('savings.profiles.editor.yours'),
  entity: p.entity_id,
  state: p.pending ? t('savings.profiles.editor.beingFilled')
    : p.since ? t('savings.profiles.editor.dataSince', { day: day(p.since) }) : t('savings.profiles.editor.noData'),
})
/** How many profiles of its own the user has, of how many. */
const countText = computed(() => {
  const max = list.value?.max_user_profiles ?? 0
  const values = { n: fmt(users.value.length), max: fmt(max) }
  return full.value ? t('savings.profiles.editor.countFull', values, max) : t('savings.profiles.editor.count', values, max)
})

// ── The form of a new profile ────────────────────────────────────────────────
const open = ref(false)
const busy = ref(false)
const error = ref<string | null>(null)
const form = reactive({
  name: '',
  entity_id: '',
  entityTouched: false,
  options: {} as Record<string, Record<string, unknown>>,
})
const devices = computed(() => list.value?.devices ?? [])
// The Home Assistant entities the profile gets (ids, not text).
const entityNames = computed(() => `sensor.nornwatt_${form.entity_id || '…'}_real, …_planned_today, …_planned_tomorrow`)
const pvDevice = computed(() => devices.value.find(d => d.kind === 'pv'))
const pvThere = computed(() => !pvDevice.value || form.options[pvDevice.value.device_id]?.mode !== 'absent')

const choiceKey = (d: ProfileOptionDevice) => Object.keys(d.fields)[0]
const choiceOf = (d: ProfileOptionDevice) => String(form.options[d.device_id]?.[choiceKey(d)] ?? d.fields[choiceKey(d)].default)

/** Choices the device cannot take in this profile, with the reason. */
function disabledOf(d: ProfileOptionDevice): Record<string, string> {
  if (!d.needs_pv || pvThere.value) return {}
  return Object.fromEntries(d.needs_pv.choices.map(c => [c, d.needs_pv!.reason]))
}

/** The device's fields as the form shows them: the choice with the help of
 *  the option chosen and the choices it cannot take. */
function specsOf(d: ProfileOptionDevice): Record<string, OptionSpec> {
  const key = choiceKey(d)
  const spec = d.fields[key]
  const help = spec.choice_help?.[choiceOf(d)]
  return {
    ...d.fields,
    [key]: { ...spec, choice_disabled: disabledOf(d),
             description: [help, spec.description].filter(Boolean).join(' ') },
  }
}

/** A device's values with the choice and every field of the option chosen
 *  set (the form leaves defaults out; the times are shown as they apply). */
function filled(d: ProfileOptionDevice, values: Record<string, unknown> | undefined): Record<string, unknown> {
  const out: Record<string, unknown> = { ...(values ?? {}) }
  const key = choiceKey(d)
  if (out[key] == null) out[key] = d.fields[key].default
  for (const [name, spec] of Object.entries(d.fields)) {
    if (!applies(spec, out, d.fields)) delete out[name]
    else if (out[name] == null && spec.default != null) out[name] = spec.default
  }
  return out
}

function setOptions(d: ProfileOptionDevice, values: Record<string, unknown> | undefined) {
  form.options[d.device_id] = filled(d, values)
  if (d.kind === 'pv' && !pvThere.value) {
    // Without PV a charger has no surplus to charge from: at once when plugged in.
    for (const other of devices.value) {
      if (other.needs_pv?.choices.includes(choiceOf(other))) {
        form.options[other.device_id] = filled(other, { [choiceKey(other)]: 'plug_in' })
      }
    }
  }
}

const slug = (name: string) => name.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 40)
function setName(name: string) {
  form.name = name
  if (!form.entityTouched) form.entity_id = slug(name)
}

/** Start a new profile, every device with its default, or as a copy of *from*
 *  with every option and its fields. */
function start(from: SavingsProfile | null = null) {
  error.value = null
  form.entityTouched = false
  setName(from ? t('savings.profiles.editor.copyName', { name: backendText(from.name) }) : '')
  form.options = Object.fromEntries(devices.value.map((d) => {
    const copied = from?.devices.find(x => x.device_id === d.device_id)?.options
    return [d.device_id, filled(d, copied ?? d.default)]
  }))
  open.value = true
}

async function save() {
  busy.value = true
  error.value = null
  try {
    const of = (kind: string) => Object.fromEntries(devices.value.filter(d => d.kind === kind)
      .map(d => [d.device_id, form.options[d.device_id]]))
    const settings: Record<string, unknown> = { batteries: of('battery'), chargers: of('charger'), devices: of('device') }
    if (pvDevice.value) settings.pv = pvThere.value
    const made = await createSavingsProfile({ name: form.name, entity_id: form.entity_id, settings })
    await reload()
    choose(made.id)
    open.value = false
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = false
  }
}

async function remove(p: SavingsProfile) {
  if (!confirm(t('savings.profiles.editor.confirmDelete', { name: backendText(p.name) }))) return
  busy.value = true
  try {
    await deleteSavingsProfile(p.id)
    if (chosen.value === p.id) choose(null)
    await reload()
  } catch (e) {
    error.value = readableError(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="panel full cfg-ui" data-testid="profile-editor">
    <h2>{{ $t('savings.profiles.editor.title') }}</h2>
    <p class="panel-hint" style="margin:0 0 10px">
      {{ $t('savings.profiles.editor.intro') }}
    </p>

    <div class="link-list">
      <div v-for="p in [...users, ...builtins]" :key="p.id" class="link-row profile-row" :data-testid="`profile-row-${p.id}`">
        <span class="link-row-main">
          {{ backendText(p.name) }}
          <span class="link-row-sub" style="white-space:normal">
            {{ rowText(p) }}
          </span>
        </span>
        <span class="profile-actions">
          <button type="button" class="btn btn-neutral" :disabled="busy || full" @click="start(p)">{{ $t('savings.profiles.editor.copyAsNew') }}</button>
          <button v-if="p.kind === 'user'" type="button" class="btn btn-danger" :disabled="busy"
                  :data-testid="`profile-delete-${p.id}`" @click="remove(p)">{{ $t('savings.profiles.editor.delete') }}</button>
        </span>
      </div>
    </div>

    <p v-if="!open" style="margin:12px 0 0">
      <button type="button" class="btn btn-primary" :disabled="busy || full" data-testid="profile-new" @click="start()">{{ $t('savings.profiles.editor.new') }}</button>
      <span v-if="list" class="panel-hint" style="margin-left:10px">
        {{ countText }}
      </span>
    </p>

    <form v-else class="profile-form" data-testid="profile-form" @submit.prevent="save">
      <p class="profile-note" role="note">
        {{ $t('savings.profiles.editor.note') }}
      </p>
      <div class="cfg-grid">
        <label class="cfg-label">
          <span class="cfg-name">{{ $t('savings.profiles.editor.name') }}</span>
          <input type="text" :value="form.name" maxlength="60" required data-testid="profile-name"
                 @input="setName(($event.target as HTMLInputElement).value)">
        </label>
        <label class="cfg-label">
          <span class="cfg-name">{{ $t('savings.profiles.editor.sensorId') }}</span>
          <input v-model="form.entity_id" type="text" maxlength="40" pattern="[a-z0-9_]+" required data-testid="profile-entity"
                 @input="form.entityTouched = true">
          <span class="cfg-entity-name">{{ entityNames }}</span>
        </label>
      </div>

      <div class="profile-devices">
        <div v-for="d in devices" :key="d.device_id" class="profile-device" :data-testid="`profile-form-${d.device_id}`">
          <span class="cfg-name">{{ d.label }}</span>
          <SchemaForm :specs="specsOf(d)" :model-value="form.options[d.device_id]"
                      :show-keys="false" :key-prefix="`${d.device_id}.`" @update:model-value="setOptions(d, $event)" />
        </div>
      </div>

      <p v-if="error" class="bad" style="font-size:.82rem;margin:8px 0 0" data-testid="profile-error">⚠ {{ error }}</p>
      <p style="margin:12px 0 0;display:flex;gap:8px">
        <button type="submit" class="btn btn-primary" :disabled="busy" data-testid="profile-save">{{ $t('savings.profiles.editor.saveAsNew') }}</button>
        <button type="button" class="btn btn-neutral" :disabled="busy" @click="open = false">{{ $t('savings.profiles.editor.cancel') }}</button>
      </p>
    </form>
  </div>
</template>

<style scoped>
.profile-row { align-items: center; }
.profile-actions { display: flex; gap: 6px; flex: none; }
.profile-actions .btn { padding: 4px 10px; font-size: .78rem; }
.profile-form { margin-top: 14px; border-top: 1px solid var(--border); padding-top: 12px; }
.profile-note { font-size: .82rem; padding: 8px 10px; border-radius: 8px; margin: 0 0 12px;
  background: color-mix(in srgb, var(--primary) 8%, var(--card)); border: 1px solid color-mix(in srgb, var(--primary) 25%, transparent); }
.profile-devices { display: flex; flex-direction: column; margin-top: 12px; }
.profile-device { display: grid; grid-template-columns: minmax(8em, 14em) minmax(0, 1fr); gap: 6px 14px; align-items: center;
  padding: 8px 0; border-top: 1px solid var(--border); }
.profile-device { align-items: start; }
.profile-device > .cfg-name { padding-top: 6px; }
@media (max-width: 640px) { .profile-device { grid-template-columns: minmax(0, 1fr); } }
</style>
