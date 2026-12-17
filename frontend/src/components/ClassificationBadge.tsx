import ClassificationIcon from './ClassificationIcon'
import { classColor, severityColor, tint } from '../lib/palette'

/**
 * A move classification as a small badge.
 * - `tint` (default): the word on a tinted background, coloured by
 *   severity (example lists on the Phase and Tactics pages);
 * - `outline`: round icon + word in the classification's own colour with a thin
 *   border (the current move in the game review).
 */
export default function ClassificationBadge({
  classification,
  variant = 'tint',
  size = 'sm',
}: {
  classification: string
  variant?: 'tint' | 'outline'
  size?: 'xs' | 'sm'
}) {
  if (variant === 'outline') {
    const color = classColor(classification)
    return (
      <span
        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-xs font-bold"
        style={{ color, border: `1px solid ${tint(color, 25)}` }}
      >
        <ClassificationIcon classification={classification} size={14} label={null} />
        {classification}
      </span>
    )
  }
  const color = severityColor(classification)
  return (
    <span
      className={size === 'xs' ? 'text-[10px] px-1 py-0.5 rounded' : 'text-xs px-2 py-0.5 rounded'}
      style={{ color, background: tint(color, 20) }}
    >
      {classification}
    </span>
  )
}
