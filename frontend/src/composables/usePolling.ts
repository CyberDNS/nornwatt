// Runs *fn* when the component is mounted and then every *intervalMs*,
// until it is unmounted: the one way a page keeps a figure fresh.
import { onMounted, onUnmounted } from 'vue'

export function usePolling(fn: () => unknown, intervalMs: number, { immediate = true }: { immediate?: boolean } = {}): void {
  let timer: ReturnType<typeof setInterval> | undefined
  onMounted(() => {
    if (immediate) fn()
    timer = setInterval(fn, intervalMs)
  })
  onUnmounted(() => clearInterval(timer))
}
