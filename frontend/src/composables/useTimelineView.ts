// The view of the device timeline (short, mid, long term): one choice for
// every device page, kept across pages and reloads.
import type { TimelineView } from '../lib/timeline/types'
import { ref } from 'vue'

const KEY = 'nornwatt.timelineView'
export const TIMELINE_VIEWS: readonly TimelineView[] = ['short', 'mid', 'long']

function stored(): TimelineView {
  try {
    const value = localStorage.getItem(KEY)
    return (TIMELINE_VIEWS as readonly string[]).includes(value ?? '') ? value as TimelineView : 'short'
  } catch {
    return 'short'
  }
}

const view = ref<TimelineView>(stored())

export function setTimelineView(value: TimelineView): void {
  view.value = value
  try {
    localStorage.setItem(KEY, value)
  } catch {
    /* storage blocked: applies until the next reload */
  }
}

export function useTimelineView() {
  return { view, setView: setTimelineView }
}
