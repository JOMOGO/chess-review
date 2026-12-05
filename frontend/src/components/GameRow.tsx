import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { colorIcon } from '../lib/format'
import ResultBadge from './ResultBadge'

/**
 * One game in a list, as a link to its review.
 *
 * - `card`: two lines in a bordered card (game list, dashboard). Line one:
 *   colour icon, `players`, an optional `badge`, and the result label;
 *   line two: `meta` on the left, `aside` (default: the date) on the right,
 *   then `external` (outside the link) when given.
 * - `compact`: one small line (drill-downs on the Ratings and Openings
 *   pages): colour icon + `players` on the left, then `aside`, the date and
 *   the result icon on the right.
 */
export default function GameRow({
  to,
  from,
  title,
  variant = 'card',
  userColor,
  result,
  playedAt,
  players,
  badge,
  meta,
  aside,
  large = false,
  external,
}: {
  to: string
  /** Where "Back" in the review returns to (`state.from`). */
  from: string
  title?: string
  variant?: 'card' | 'compact'
  userColor: string
  result: string
  playedAt: string
  players: ReactNode
  badge?: ReactNode
  meta?: ReactNode
  aside?: ReactNode
  /** Card only: bigger colour icon and bolder result (the full game list). */
  large?: boolean
  /** Card only: shown at the bottom right, outside the row's link (e.g. a
   * link to the game at its source). */
  external?: ReactNode
}) {
  const date = new Date(playedAt).toLocaleDateString()
  if (variant === 'compact') {
    return (
      <Link
        to={to}
        state={{ from }}
        title={title}
        className="block rounded px-2 py-1.5 text-xs flex items-center justify-between hover:bg-gray-700/50"
        style={{ color: 'var(--text-secondary)' }}
      >
        <span className="truncate">
          {colorIcon(userColor)} {players}
        </span>
        <span className="flex items-center gap-3 flex-shrink-0">
          {aside}
          <span style={{ color: 'var(--text-muted)' }}>{date}</span>
          <ResultBadge result={result} />
        </span>
      </Link>
    )
  }
  const card = (
    <>
      <div className="flex justify-between items-center">
        <div className="flex items-center gap-2">
          <span className={large ? 'text-lg' : undefined}>{colorIcon(userColor)}</span>
          <span className="text-sm" style={{ color: 'var(--text-primary)' }}>{players}</span>
          {badge}
        </div>
        <ResultBadge result={result} variant="label" className={large ? 'text-sm font-medium' : 'text-sm'} />
      </div>
      <div
        className={`flex justify-between text-xs mt-1 ${large ? 'ml-7' : 'ml-6'}`}
        style={{ color: 'var(--text-muted)' }}
      >
        {meta}
        {aside ?? <span>{date}</span>}
      </div>
    </>
  )
  const cardStyle = { background: 'var(--bg-card)', borderColor: 'var(--border)' }
  if (external) {
    // The extra link sits beside the row's link, not inside it: a link
    // within a link is invalid HTML and would also open the review.
    return (
      <div
        className="flex items-end rounded-lg border hover:border-indigo-500 transition-colors"
        style={cardStyle}
      >
        <Link to={to} state={{ from }} title={title} className="block flex-1 min-w-0 p-3">
          {card}
        </Link>
        <div className="flex-shrink-0 pr-3 pb-3 text-xs">{external}</div>
      </div>
    )
  }
  return (
    <Link
      to={to}
      state={{ from }}
      title={title}
      className="block rounded-lg p-3 border hover:border-indigo-500 transition-colors"
      style={cardStyle}
    >
      {card}
    </Link>
  )
}
