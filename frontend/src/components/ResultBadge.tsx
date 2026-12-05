import type { ReactNode } from 'react'
import { resultBackground, resultColor, resultIcon, resultLabel } from '../lib/format'

/**
 * A game's result from the user's side, in one of three looks:
 * - `icon`: just ✓ / ✕ / ½ (compact game rows); a draw in the muted colour;
 * - `label`: "✓ Win" / "✕ Loss" / "½ Draw" (game lists);
 * - `pill`: tinted background with `children` as the text (game review).
 * The icon-only look still has a text alternative for screen readers.
 */
export default function ResultBadge({
  result,
  variant = 'icon',
  className = '',
  children,
}: {
  result: string
  variant?: 'icon' | 'label' | 'pill'
  className?: string
  children?: ReactNode
}) {
  const label = resultLabel(result)
  if (variant === 'pill') {
    return (
      <span
        className={`px-2 py-0.5 rounded ${className}`}
        style={{ color: resultColor(result), background: resultBackground(result) }}
      >
        {children ?? label}
      </span>
    )
  }
  if (variant === 'label') {
    return (
      <span className={className} style={{ color: resultColor(result) }}>
        {resultIcon(result)} {label}
      </span>
    )
  }
  const color = result === 'win' || result === 'loss' ? resultColor(result) : 'var(--text-muted)'
  return (
    <span className={className} style={{ color }} title={label}>
      <span aria-hidden>{resultIcon(result)}</span>
      <span className="sr-only">{label}</span>
    </span>
  )
}
