// The answer line of a page (lib/answer), from what the page has loaded and
// what the attention banner already says.
import type { ComputedRef } from 'vue'
import type { Answer, AnswerInput } from '../lib/answer'
import { computed } from 'vue'
import { answerOf, problemsOf } from '../lib/answer'
import { injectStatus } from './useStatus'

export function useAnswer(input: () => Omit<AnswerInput, 'problems'>): ComputedRef<Answer> {
  const status = injectStatus()
  return computed(() => answerOf({ ...input(), problems: problemsOf(status.value) }))
}
