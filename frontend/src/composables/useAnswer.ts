// The answer line of a page (lib/answer), from what the page has loaded and
// what the warnings of the bar at the bottom already say.
import type { ComputedRef } from 'vue'
import type { Answer, AnswerInput } from '../lib/answer'
import { computed } from 'vue'
import { answerOf, problemsOf } from '../lib/answer'
import { carWillMiss } from '../lib/deviceNow'
import { vehicles } from '../stores/inventory'
import { injectStatus } from './useStatus'

export function useAnswer(input: () => Omit<AnswerInput, 'problems'>): ComputedRef<Answer> {
  const status = injectStatus()
  // A car that will miss its goal is a warning of the bar too.
  const cars = computed(() => vehicles.value.filter(v => carWillMiss(v)).length)
  return computed(() => answerOf({ ...input(), problems: problemsOf(status.value) + cars.value }))
}
