// The English catalogue: one JSON file per area of the UI (nav.json,
// home.json, …), each with the area as its one top-level key.  English is
// the source language: every id is here, and other languages fall back to it.
import type { Messages } from '../../pseudo'
import { mergeAreas } from '../../messages'

export default mergeAreas(import.meta.glob<Messages>('./*.json', { eager: true, import: 'default' }))
