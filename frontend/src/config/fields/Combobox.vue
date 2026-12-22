<script lang="ts">
let counter = 0
const MAX_SHOWN = 80

/** A suggestion: what is set, how it reads, a second line and a note at the right. */
export interface ComboItem { value: string, label?: string | null, detail?: string | null, meta?: string | null }
</script>

<script setup lang="ts">
import { computed, ref, watch, nextTick } from 'vue'

// A text field with a searchable list of suggestions underneath.  Typing
// filters the list by every word (in any order) over each item's value,
// label and detail; ↑ ↓ Enter pick, Escape closes.  Free text is allowed:
// what is typed is the value.  Items: { value, label?, detail?, meta? }.
// With `pickOnly` the field shows the label of the chosen item, typing only
// searches (also the value, e.g. a code), and only picking an item sets it.
const props = withDefaults(defineProps<{
  modelValue?: unknown
  items?: ComboItem[]
  placeholder?: string
  ariaLabel?: string | null
  /** Default: "No matches". */
  emptyText?: string
  pickOnly?: boolean
}>(), { modelValue: undefined, items: () => [], placeholder: '', ariaLabel: null, emptyText: '', pickOnly: false })
const emit = defineEmits<{ 'update:modelValue': [value: string | undefined] }>()

const listId = `combo-${++counter}`
const textOf = (v: unknown) => (v == null ? '' : String(v))
// The text of a value: itself, or with pickOnly its item's label.
const shown = (v: unknown): string => {
  if (!props.pickOnly) return textOf(v)
  const item = props.items.find(i => (i.value ?? '') === (v ?? ''))
  return item ? String(item.label ?? item.value) : textOf(v)
}
const text = ref(shown(props.modelValue))
const open = ref(false)
const active = ref(-1)
const list = ref<HTMLElement | null>(null)
watch(() => props.modelValue, (v) => {
  if (props.pickOnly) text.value = shown(v)
  else if ((v ?? '') !== text.value.trim()) text.value = textOf(v)
})
watch(() => props.items, () => { if (props.pickOnly && !open.value) text.value = shown(props.modelValue) })

const matches = computed<ComboItem[]>(() => {
  const q = text.value.trim().toLowerCase()
  // The field shows a chosen value: list everything, so it can be changed.
  const all = !q || (props.pickOnly ? q === shown(props.modelValue).toLowerCase()
    : props.items.some(i => String(i.value).toLowerCase() === q))
  if (all) return props.items.slice(0, MAX_SHOWN)
  const words = q.split(/\s+/)
  // Best first: most search words that are whole words of the label (the
  // friendly name), every word in the label, the label starting with the
  // first word, the shorter (closer) label, then the list's own order.
  const scored: [number, number, number, number, ComboItem][] = []
  props.items.forEach((item, i) => {
    const label = String(item.label ?? item.value).toLowerCase()
    const hay = `${item.value} ${label} ${item.detail ?? ''}`.toLowerCase()
    if (!words.every(w => hay.includes(w))) return
    const tokens = new Set(label.split(/[^a-z0-9äöüß]+/))
    const whole = words.filter(w => tokens.has(w)).length
    const score = (words.every(w => label.includes(w)) ? 0 : 2) + (label.startsWith(words[0]) ? 0 : 1)
    // The exact value typed (a code) comes first.
    const exact = String(item.value).toLowerCase() === q ? 1 : 0
    scored.push([-whole - 10 * exact, score, label.length, i, item])
  })
  scored.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3])
  return scored.slice(0, MAX_SHOWN).map(([, , , , item]) => item)
})
const more = computed(() => matches.value.length >= MAX_SHOWN)

function onInput(e: Event) {
  text.value = (e.target as HTMLInputElement).value
  open.value = true
  active.value = -1
  if (!props.pickOnly) emit('update:modelValue', text.value.trim() || undefined)
}
function pick(item: ComboItem) {
  text.value = props.pickOnly ? String(item.label ?? item.value) : String(item.value)
  open.value = false
  emit('update:modelValue', item.value)
}
function close() {
  open.value = false
  // An unfinished search is dropped: the field shows the chosen item again.
  if (props.pickOnly) text.value = shown(props.modelValue)
}
function onFocus(e: FocusEvent) {
  open.value = true
  if (props.pickOnly) (e.target as HTMLInputElement).select?.()
}
async function move(step: number) {
  if (!open.value) { open.value = true; return }
  const n = matches.value.length
  if (!n) return
  active.value = (active.value + step + n) % n
  await nextTick()
  list.value?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' })
}
function onEnter(e: KeyboardEvent) {
  if (open.value && matches.value[active.value]) { e.preventDefault(); pick(matches.value[active.value]) }
}
const isChosen = (item: ComboItem) => (props.pickOnly ? (item.value ?? '') === (props.modelValue ?? '')
  : String(item.value) === text.value.trim())
</script>

<template>
  <div class="cfg-combo" @focusout="close">
    <input type="text" :value="text" :placeholder="placeholder" :aria-label="ariaLabel ?? undefined"
           role="combobox" :aria-expanded="open" :aria-controls="listId" aria-autocomplete="list"
           autocapitalize="off" autocomplete="off" spellcheck="false"
           @focus="onFocus" @click="open = true" @input="onInput"
           @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)"
           @keydown.enter="onEnter" @keydown.esc="close" />
    <ul v-if="open && (items.length || text)" :id="listId" ref="list" class="cfg-combo-list" role="listbox">
      <li v-for="(item, i) in matches" :key="item.value" role="option" :aria-selected="i === active"
          :class="{ active: i === active, chosen: isChosen(item) }"
          @mousedown.prevent="pick(item)">
        <span class="cfg-combo-main">
          <span class="cfg-combo-label">{{ item.label || item.value }}</span>
          <span v-if="item.meta" class="cfg-combo-meta">{{ item.meta }}</span>
        </span>
        <span v-if="item.detail" class="cfg-combo-detail">{{ item.detail }}</span>
      </li>
      <li v-if="!matches.length" class="cfg-combo-empty">{{ emptyText || $t('settings.combo.noMatches') }}</li>
      <li v-else-if="more" class="cfg-combo-empty">{{ $t('settings.combo.narrow') }}</li>
    </ul>
  </div>
</template>
