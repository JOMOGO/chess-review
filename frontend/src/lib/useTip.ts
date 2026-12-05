import { useEffect, useId, useRef, useState, type FocusEvent } from 'react'

/**
 * The open/closed logic every tooltip in the app shares (`InfoTip`, motif
 * names): open on hover, focus or click; close on Escape (wherever the focus
 * is, also when it was opened by hovering), on a mouse-down outside
 * `rootRef` and when the caller hides it (mouse leaves, focus moves away).
 * `id` is for the `aria-describedby` link.
 */
export function useTip() {
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLSpanElement>(null)
  const id = useId()
  // When it was last opened. A click right after focus/hover opened it (the
  // mouse-down that focuses the trigger) must not close it again at once.
  const openedAt = useRef(0)

  const show = () => {
    if (!open) openedAt.current = Date.now()
    setOpen(true)
  }
  const hide = () => setOpen(false)
  const toggle = () => {
    if (open && Date.now() - openedAt.current > 300) setOpen(false)
    else show()
  }
  /** Open on keyboard focus only, not on the focus a mouse click gives (for
   * a tooltip on a button or link, which the click itself acts on). */
  const showOnKeyboardFocus = (e: FocusEvent<HTMLElement>) => {
    if (e.currentTarget.matches(':focus-visible')) show()
  }

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      const root = rootRef.current
      if (!root || !root.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        setOpen(false)
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open])

  return { open, id, rootRef, show, hide, toggle, showOnKeyboardFocus }
}
