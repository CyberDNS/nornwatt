// What a field can see of the forms around it: each SchemaForm provides a
// scope whose lookup(key) finds the value of the nearest field named `key`
// (its own mapping first, then the enclosing forms); lookup(key, accept)
// skips values `accept` rejects (e.g. Array.isArray when a list is wanted and
// a nearer field of the same name is something else).  Used by fields whose
// suggestions depend on values elsewhere (EntityValueInput, MapEditor).
import type { ComputedRef, InjectionKey } from 'vue'

export interface FormScope {
  /** The value of the nearest field named *key* (that *accept* takes). */
  lookup: (key: string, accept?: (value: unknown) => boolean) => unknown
  /** Sets several fields of the nearest form at once (undefined removes one). */
  update: (patch: Record<string, unknown>) => void
}

export const FORM_SCOPE: InjectionKey<FormScope> = Symbol('cfg-form-scope')

/** The part ('main' | 'expert') of the form a field is in: an object's fields follow it. */
export const FORM_PART: InjectionKey<ComputedRef<'main' | 'expert' | undefined>> = Symbol('form-part')

/** The entities the form around a picker already uses: entities of the same Home Assistant devices are offered first. */
export const USED_ENTITIES: InjectionKey<ComputedRef<string[]>> = Symbol('used-entities')

/** The setting a link leads to (the settings search): shown, marked and scrolled to. */
export const FOCUS_FIELD: InjectionKey<ComputedRef<string | null>> = Symbol('focus-field')

/** Whether the page is one of the expert group (its fields name their config.yaml key). */
export const EXPERT_PAGE: InjectionKey<ComputedRef<boolean>> = Symbol('expert-page')
