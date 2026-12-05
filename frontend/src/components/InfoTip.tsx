import type { ReactNode } from 'react'
import TipBubble from './TipBubble'
import { useTip } from '../lib/useTip'

/**
 * Inline help. Hovering, focusing (keyboard) or clicking it shows a
 * popover with the explanation; Escape, moving focus away or clicking
 * elsewhere hides it. The trigger is linked to the explanation with
 * `aria-describedby`, so a screen reader reads it.
 *
 * Without `term` the trigger is a small "i" button. With `term` the trigger
 * is that piece of text itself (a motif name, say): focusable with Tab,
 * dotted underline, and the popover is a `TipBubble` (fixed position, kept
 * inside the window, not clipped by a card or a `truncate` label). The text
 * stays inline, so it wraps and truncates like the text around it.
 *
 * Don't put it inside another button or link (invalid HTML, and a click
 * would also trigger the outer element): lay the outer button over the
 * card instead, as Rating Performance does, or use `useMotifHostTip` for a
 * motif name inside a button or link (the Tactical Patterns cards).
 */
export default function InfoTip({
  children,
  label = 'More info',
  term,
  side = 'top',
  align = 'center',
  wide = false,
}: {
  children: ReactNode
  label?: string
  /** The text to put the explanation on, instead of the "i" button. */
  term?: ReactNode
  side?: 'top' | 'bottom'
  align?: 'center' | 'left' | 'right'
  wide?: boolean
}) {
  const { open, id, rootRef, show, hide, toggle } = useTip()

  if (term !== undefined) {
    return (
      <>
        <span
          ref={rootRef}
          tabIndex={0}
          aria-describedby={id}
          onClick={toggle}
          onMouseEnter={show}
          onMouseLeave={hide}
          onFocus={show}
          onBlur={hide}
          className="underline decoration-dotted underline-offset-2 cursor-help rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--focus-ring)]"
        >
          {term}
        </span>
        <span id={id} hidden>
          {children}
        </span>
        {open && (
          <TipBubble anchorRef={rootRef} side={side} align={align} wide={wide}>
            {children}
          </TipBubble>
        )}
      </>
    )
  }

  return (
    <span ref={rootRef} className="relative inline-block align-middle">
      <button
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-describedby={open ? id : undefined}
        onClick={toggle}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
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
          id={id}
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
