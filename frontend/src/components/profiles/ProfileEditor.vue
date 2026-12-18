<script setup lang="ts">
import type { OptionSpec, ProfileOptionDevice, SavingsProfile } from '../../lib/savingsProfile'
import { computed, reactive, ref } from 'vue'
import { createSavingsProfile, deleteSavingsProfile } from '../../api.js'
import { applies } from '../../config/fields/when.js'
import { useSavingsProfiles } from '../../lib/savingsProfile'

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
const day = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : '—')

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
  setName(from ? `${from.name} (copy)` : '')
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
    const text = String((e as Error).message ?? e)
    const detail = text.match(/"detail":\s*"([^"]+)"/)?.[1]
    error.value = detail ?? text
  } finally {
    busy.value = false
  }
}

async function remove(p: SavingsProfile) {
  if (!confirm(`Delete "${p.name}" with all its figures and its Home Assistant entities? This cannot be undone.`)) return
  busy.value = true
  try {
    await deleteSavingsProfile(p.id)
    if (chosen.value === p.id) choose(null)
    await reload()
  } catch (e) {
    error.value = String((e as Error).message ?? e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="panel full cfg-ui" data-testid="profile-editor">
    <h2>Comparison profiles</h2>
    <p class="panel-hint" style="margin:0 0 10px">
      Each profile is a house without Nornwatt the real one is compared with, recorded all the time. The built-in
      levels follow your devices. Your own profiles fix what each device does; a device added later runs there with
      its default.
    </p>

    <div class="link-list">
      <div v-for="p in [...users, ...builtins]" :key="p.id" class="link-row profile-row" :data-testid="`profile-row-${p.id}`">
        <span class="link-row-main">
          {{ p.name }}
          <span class="link-row-sub" style="white-space:normal">
            · {{ p.kind === 'builtin' ? 'built-in' : 'yours' }} · sensor id {{ p.entity_id }} ·
            {{ p.pending ? 'being filled' : p.since ? `data since ${day(p.since)}` : 'no data yet' }}
          </span>
        </span>
        <span class="profile-actions">
          <button type="button" class="btn btn-neutral" :disabled="busy || full" @click="start(p)">Copy as new…</button>
          <button v-if="p.kind === 'user'" type="button" class="btn btn-danger" :disabled="busy"
                  :data-testid="`profile-delete-${p.id}`" @click="remove(p)">Delete</button>
        </span>
      </div>
    </div>

    <p v-if="!open" style="margin:12px 0 0">
      <button type="button" class="btn btn-primary" :disabled="busy || full" data-testid="profile-new" @click="start()">New profile…</button>
      <span v-if="list" class="panel-hint" style="margin-left:10px">
        {{ users.length }} of {{ list.max_user_profiles }} profiles of your own{{ full ? ': delete one to add another' : '' }}
      </span>
    </p>

    <form v-else class="profile-form" data-testid="profile-form" @submit.prevent="save">
      <p class="profile-note" role="note">
        A profile cannot be changed once saved. To change one, save a copy as a new profile: the old one keeps its
        figures until you delete it. The new profile is filled from the measurements of about the last 15 days; there
        are no figures for it before.
      </p>
      <div class="cfg-grid">
        <label class="cfg-label">
          <span class="cfg-name">Name</span>
          <input type="text" :value="form.name" maxlength="60" required data-testid="profile-name"
                 @input="setName(($event.target as HTMLInputElement).value)">
        </label>
        <label class="cfg-label">
          <span class="cfg-name">Home Assistant sensor id</span>
          <input v-model="form.entity_id" type="text" maxlength="40" pattern="[a-z0-9_]+" required data-testid="profile-entity"
                 @input="form.entityTouched = true">
          <span class="cfg-entity-name">sensor.nornwatt_{{ form.entity_id || '…' }}_real, …_planned_today, …_planned_tomorrow</span>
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
        <button type="submit" class="btn btn-primary" :disabled="busy" data-testid="profile-save">Save as new profile</button>
        <button type="button" class="btn btn-neutral" :disabled="busy" @click="open = false">Cancel</button>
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
