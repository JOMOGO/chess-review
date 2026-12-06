import { useCallback, useSyncExternalStore } from 'react'

/** Whether the window is at least `px` CSS px wide (a viewport breakpoint,
 * e.g. 640 for `sm`, 1024 for `lg`), for settings a CSS class cannot reach:
 * chart props such as the axis layout or the tick angle. Follows the window
 * as it is resized. */
export function useMinWidth(px: number): boolean {
  const query = `(min-width: ${px}px)`
  const subscribe = useCallback((onChange: () => void) => {
    const list = window.matchMedia(query)
    list.addEventListener('change', onChange)
    return () => list.removeEventListener('change', onChange)
  }, [query])
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches)
}
