import { useLayoutEffect, useRef, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'

const MARGIN = 8 // from the window edge
const GAP = 6 // from the anchor

/**
 * The popover of a tooltip on a piece of text (a motif name), in the same
 * style as `InfoTip`'s. It is rendered at the end of the page with a fixed
 * position, so a card with `overflow: hidden`, a `truncate` label or a
 * neighbouring element can't clip or cover it, and it doesn't take on the
 * text style of where it is used (uppercase, bold, a colour). It is placed
 * next to `anchorRef`: on `side` when there is room (else the other side),
 * shifted to stay inside the window, following the anchor when the page
 * scrolls and hidden while the anchor is out of view.
 *
 * It is only the visible copy: the text a screen reader reads is linked to
 * the trigger with `aria-describedby` (an always-present hidden element), so
 * this one is `aria-hidden`. It takes no mouse events, so it never gets in
 * the way of a click and moving onto it counts as leaving the trigger.
 */
export default function TipBubble({
  anchorRef,
  side = 'top',
  align = 'center',
  wide = false,
  children,
}: {
  anchorRef: RefObject<HTMLElement | null>
  side?: 'top' | 'bottom'
  align?: 'center' | 'left' | 'right'
  wide?: boolean
  children: ReactNode
}) {
  const ref = useRef<HTMLSpanElement>(null)

  useLayoutEffect(() => {
    const place = () => {
      const el = ref.current
      const anchor = anchorRef.current
      if (!el || !anchor) return
      const a = anchor.getBoundingClientRect()
      const vw = document.documentElement.clientWidth
      const vh = document.documentElement.clientHeight
      if (a.bottom < 0 || a.top > vh || (a.width === 0 && a.height === 0)) {
        el.style.visibility = 'hidden'
        return
      }
      const w = el.offsetWidth
      const h = el.offsetHeight
      const roomAbove = a.top - GAP - MARGIN
      const roomBelow = vh - a.bottom - GAP - MARGIN
      const above = side === 'top'
        ? h <= roomAbove || roomAbove >= roomBelow
        : !(h <= roomBelow || roomBelow >= roomAbove)
      const top = above ? a.top - GAP - h : a.bottom + GAP
      const left =
        align === 'left' ? a.left : align === 'right' ? a.right - w : a.left + a.width / 2 - w / 2
      el.style.top = `${Math.max(MARGIN, Math.min(top, vh - MARGIN - h))}px`
      el.style.left = `${Math.max(MARGIN, Math.min(left, vw - MARGIN - w))}px`
      el.style.visibility = 'visible'
    }
    place()
    window.addEventListener('scroll', place, true)
    window.addEventListener('resize', place)
    return () => {
      window.removeEventListener('scroll', place, true)
      window.removeEventListener('resize', place)
    }
  }, [anchorRef, side, align, children])

  return createPortal(
    <span
      ref={ref}
      role="tooltip"
      aria-hidden="true"
      className={`fixed z-50 ${wide ? 'w-80' : 'w-64'} p-2.5 text-xs rounded-md border shadow-lg text-left pointer-events-none`}
      style={{
        top: 0,
        left: 0,
        maxWidth: `calc(100vw - ${2 * MARGIN}px)`,
        visibility: 'hidden',
        color: 'var(--text-primary)',
        background: 'var(--tooltip-bg)',
        borderColor: 'var(--border)',
      }}
    >
      {children}
    </span>,
    document.body,
  )
}
