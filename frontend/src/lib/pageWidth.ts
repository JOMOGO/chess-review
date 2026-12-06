import { createContext, useContext, useLayoutEffect } from 'react'

/**
 * How wide a page may become (see "Width and breakpoints" in frontend/CLAUDE.md).
 *
 * - `read`: a text page (Settings): the normal frame, the content left-aligned
 *   at a reading measure of 48rem.
 * - `normal` (the default): content up to 78rem (1248 px), the width every
 *   page had up to 2.3.
 * - `wide`: a data page that uses a large screen: content up to 112.5rem
 *   (1800 px).
 *
 * The navigation bar always takes the wide frame, so it stays in place when
 * the user moves between pages of different widths. App.tsx owns the state;
 * a page only calls `usePageWidth`.
 */
export type PageWidth = 'read' | 'normal' | 'wide'

interface PageWidthState {
  width: PageWidth
  setWidth: (width: PageWidth) => void
}

export const PageWidthContext = createContext<PageWidthState>({
  width: 'normal',
  setWidth: () => {},
})

/** Called once at the top of a page that is not `normal`. Applied before the
 * first paint; back to `normal` when the page goes away. */
export function usePageWidth(width: PageWidth): void {
  const { setWidth } = useContext(PageWidthContext)
  useLayoutEffect(() => {
    setWidth(width)
    return () => setWidth('normal')
  }, [width, setWidth])
}

/** The classes of the frame (max width, centring, side gutters) for <main>
 * (the page's width) and the navigation bar (always `wide`). */
export function pageFrameClass(width: PageWidth): string {
  return width === 'wide' ? 'page-frame page-frame-wide' : 'page-frame page-frame-normal'
}
