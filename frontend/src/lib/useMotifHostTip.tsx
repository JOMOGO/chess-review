import { useRef } from 'react'
import TipBubble from '../components/TipBubble'
import { MotifExplanation } from '../components/MotifName'
import { motifDescription, motifSingular } from './motifs'
import { useTip } from './useTip'

/**
 * The explanation of one or more motifs whose names sit inside a button or
 * link (a clickable card, a list row, a link to a game), where no `InfoTip`
 * or other focusable element may go. Nothing is added inside the host that
 * can be clicked or focused:
 *
 * - `hostProps` go on the button or link: keyboard focus opens the bubble
 *   (focus from a mouse click doesn't), leaving closes it, and
 *   `aria-describedby` points at the always-present hidden text, so a screen
 *   reader reads the explanation with the control. With `hoverHost`, hovering
 *   the whole host opens it too (for a card or row that *is* the motif).
 * - `zoneProps` go on a plain span around the name(s): without `hoverHost`,
 *   hovering that span opens it (for a link that only mentions the motif).
 * - `anchorRef` goes on the element the bubble is placed next to (the name).
 * - `nodes` render the hidden text and the bubble; put them anywhere inside
 *   or next to the host (the hidden text is excluded from the control's own
 *   name, the bubble is portalled out of it).
 *
 * Escape closes it, as for every tooltip (`useTip`). Motifs without an
 * explanation are left out; with none left, every part is empty.
 */
export function useMotifHostTip(
  motifs: readonly string[],
  { hoverHost = false, side = 'top' as 'top' | 'bottom' } = {},
) {
  const { open, id, show, hide, showOnKeyboardFocus } = useTip()
  const anchorRef = useRef<HTMLSpanElement>(null)
  const described = motifs.filter((m) => motifDescription(m))

  if (described.length === 0) {
    return { hostProps: {}, zoneProps: {}, anchorRef, nodes: null }
  }

  const hover = { onMouseEnter: show, onMouseLeave: hide }
  return {
    hostProps: {
      onFocus: showOnKeyboardFocus,
      onBlur: hide,
      'aria-describedby': id,
      ...(hoverHost ? hover : {}),
    },
    zoneProps: hoverHost ? {} : hover,
    anchorRef,
    nodes: (
      <>
        <span id={id} hidden>
          {described.map((m) => `${motifSingular(m)}: ${motifDescription(m)}`).join(' ')}
        </span>
        {open && (
          <TipBubble anchorRef={anchorRef} side={side}>
            {described.map((m, i) => (
              <span key={m} className={`block ${i > 0 ? 'mt-1' : ''}`}>
                <MotifExplanation motif={m} />
              </span>
            ))}
          </TipBubble>
        )}
      </>
    ),
  }
}
