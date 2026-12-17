import type { ReactNode } from 'react'
import { CLASS_DISC_GLYPH, classDiscColor } from '../lib/palette'

// The glyphs, drawn in a 24 x 24 box with round strokes. A dot is a stroke
// of no length.
function Question({ x, scale = 1 }: { x: number; scale?: number }) {
  return (
    <path
      transform={`translate(${x} 12) scale(${scale})`}
      d="M-2.6-2.9a2.7 2.7 0 1 1 4.1 2.3C.4.2 0 .8 0 1.9M0 5.3v.01"
    />
  )
}

function Exclamation({ x, scale = 1 }: { x: number; scale?: number }) {
  return <path transform={`translate(${x} 12) scale(${scale})`} d="M0-5.4v7M0 5.3v.01" />
}

const GLYPHS: Record<string, ReactNode> = {
  brilliant: <><Exclamation x={8.6} /><Exclamation x={15.4} /></>,
  best: (
    <path
      fill={CLASS_DISC_GLYPH}
      strokeWidth={1.2}
      d="M12 5l1.94 4.73 5.1.38-3.9 3.31 1.21 4.97L12 15.7l-4.35 2.69 1.21-4.97-3.9-3.31 5.1-.38z"
    />
  ),
  good: <path d="M7 12.6l3.5 3.5 6.7-7.5" />,
  inaccuracy: <><Question x={8.4} /><Exclamation x={15.8} /></>,
  mistake: <Question x={11.9} scale={1.2} />,
  miss: <path d="M8 8l8 8M16 8l-8 8" />,
  blunder: <><Question x={7.9} /><Question x={16} /></>,
}

/**
 * A move classification as a round icon: a disc in the classification's
 * colour with its glyph (star, check, ?!, ?, cross, ??). Used on the board,
 * in the move list, the summary and beside the word.
 *
 * It carries the classification's name for a screen reader (`label` says
 * something else); pass `label={null}` where the name is next to it as text,
 * so it isn't read twice. `ring` adds a light edge and a shadow, to stand out
 * on the board's squares. Nothing is drawn for an unknown classification.
 */
export default function ClassificationIcon({
  classification,
  size = 16,
  label = classification,
  ring = false,
  className = '',
}: {
  classification: string
  /** Width and height in px. */
  size?: number
  label?: string | null
  ring?: boolean
  className?: string
}) {
  const glyph = GLYPHS[classification]
  if (!glyph) return null
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke={CLASS_DISC_GLYPH}
      strokeWidth={2.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`shrink-0 ${ring ? 'drop-shadow-sm' : ''} ${className}`}
      {...(label === null ? { 'aria-hidden': true } : { role: 'img', 'aria-label': label })}
    >
      <circle
        cx={12}
        cy={12}
        r={ring ? 11.2 : 12}
        fill={classDiscColor(classification)}
        stroke={ring ? undefined : 'none'}
        strokeWidth={1.4}
      />
      {glyph}
    </svg>
  )
}
