import { useState, useRef, useEffect, useId, type ReactNode } from 'react'

/**
 * Inline help icon. Hovering, focusing (keyboard) or clicking it shows a
 * popover with the explanation; Escape, moving focus away or clicking
 * elsewhere hides it. The button is linked to the popover with
 * `aria-describedby`, so a screen reader reads the text when it is open.
 *
 * Don't put it inside another button or link (invalid HTML, and a click
 * would also trigger the outer element): lay the outer button over the
 * card instead, as Tactical Patterns and Rating Performance do.
 */
export default function InfoTip({
  children,
  label = 'More info',
  side = 'top',
  align = 'center',
  wide = false,
}: {
  children: ReactNode
  label?: string
  side?: 'top' | 'bottom'
  align?: 'center' | 'left' | 'right'
  wide?: boolean
}) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLSpanElement>(null)
  const tipId = useId()
  // When it was last opened. A click right after focus/hover opened it (the
  // mouse-down that focuses the button) must not close it again at once.
  const openedAt = useRef(0)
  const show = () => {
    if (!open) openedAt.current = Date.now()
    setOpen(true)
  }
  const toggle = () => {
    if (open && Date.now() - openedAt.current > 300) setOpen(false)
    else show()
  }

  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  // Escape closes it wherever the focus is (also when it was opened by
  // hovering), without reaching page-level key handlers.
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

  return (
    <span ref={ref} className="relative inline-block align-middle">
      <button
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-describedby={open ? tipId : undefined}
        onClick={toggle}
        onMouseEnter={show}
        onMouseLeave={() => setOpen(false)}
        onFocus={show}
        onBlur={() => setOpen(false)}
        className="w-4 h-4 inline-flex items-center justify-center rounded-full text-[10px] font-bold border align-middle leading-none"
        style={{
          color: 'var(--text-secondary)',
          borderColor: 'var(--border)',
          background: 'var(--bg-card)',
        }}
      >
        i
      </button>
      {open && (
        <span
          id={tipId}
          role="tooltip"
          className={`absolute z-50 ${wide ? 'w-80' : 'w-64'} p-2.5 text-xs rounded-md border shadow-lg ${
            align === 'right' ? 'right-0' : align === 'left' ? 'left-0' : 'left-1/2 -translate-x-1/2'
          } ${
            side === 'top' ? 'bottom-full mb-1.5' : 'top-full mt-1.5'
          }`}
          style={{
            color: 'var(--text-primary)',
            background: 'var(--bg-card)',
            borderColor: 'var(--border)',
          }}
        >
          {children}
        </span>
      )}
    </span>
  )
}
