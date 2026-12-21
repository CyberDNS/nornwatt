// What the live status says for the whole app, apart from the snapshot
// itself (composables/useStatus feeds these): the plan's version, whether
// a new plan is being made, and the devices' names.
import { ref } from 'vue'

/** Bumped whenever the server publishes a new plan (SSE 'plan' event):
 *  watch it to refetch plan data the moment the optimizer finishes. */
export const planVersion = ref(0)

/** True while the server is (re)solving the plan.  Fed by the status
 *  payload's `planning` flag; markPlanning() sets it optimistically right
 *  after a plan-affecting edit so the indicator appears instantly instead
 *  of waiting for the next status push (~3 s). */
export const planning = ref(false)
export function markPlanning(): void { planning.value = true }

/** Display name per device id (the config's label), from the last status. */
export const deviceLabels = ref<Record<string, string>>({})
export function labelOf(id: string): string { return deviceLabels.value[id] ?? id }
