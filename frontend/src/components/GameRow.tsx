import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { colorIcon, formatDate } from '../lib/format'
import ResultBadge from './ResultBadge'
import { Skeleton, SkeletonText } from './Skeleton'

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
  const date = formatDate(playedAt)
  if (variant === 'compact') {
    return (
      <Link
        to={to}
        state={{ from }}
        title={title}
        className="block rounded px-2 py-1.5 text-xs flex items-center justify-between hover:bg-raised"
        style={{ color: 'var(--text-secondary)' }}
      >
        <span className="truncate min-w-0">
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
  // The card adapts to its own width (a container query, see "Width and
  // breakpoints" in frontend/CLAUDE.md): from @md (28rem) on, `meta` and the
  // date share line two; narrower, the date drops under `meta`, which may
  // wrap. The players' names wrap instead of pushing the result out.
  const card = (
    <>
      <div className="flex justify-between items-center gap-x-3">
        <div className="flex items-center gap-2 min-w-0">
          <span className={`shrink-0 ${large ? 'text-lg' : ''}`}>{colorIcon(userColor)}</span>
          {/* Names and badges flow as text, so a long pair of names wraps
              beside the icon and the badges follow on the last line. */}
          <span className="min-w-0">
            <span className="text-sm" style={{ color: 'var(--text-primary)' }}>{players}</span>
            {badge && <span className="inline-flex items-center gap-2 ml-2 align-middle empty:hidden">{badge}</span>}
          </span>
        </div>
        <ResultBadge result={result} variant="label"
          className={`shrink-0 whitespace-nowrap ${large ? 'text-sm font-medium' : 'text-sm'}`} />
      </div>
      <div
        className={`flex flex-col gap-0.5 @md:flex-row @md:justify-between @md:gap-3 text-xs mt-1 ${large ? 'ml-7' : 'ml-6'}`}
        style={{ color: 'var(--text-muted)' }}
      >
        <div className="min-w-0">{meta}</div>
        <div className="shrink-0 whitespace-nowrap">{aside ?? <span>{date}</span>}</div>
      </div>
    </>
  )
  const cardStyle = { background: 'var(--bg-card)', borderColor: 'var(--border)' }
  if (external) {
    // The extra link sits beside the row's link, not inside it: a link
    // within a link is invalid HTML and would also open the review. In a
    // narrow card it gets a line of its own at the bottom right.
    return (
      <div className="@container rounded-lg border hover:border-indigo-500 transition-colors" style={cardStyle}>
        <div className="flex flex-col @md:flex-row @md:items-end">
          <Link to={to} state={{ from }} title={title} className="block flex-1 min-w-0 p-3 pb-1 @md:pb-3">
            {card}
          </Link>
          <div className="flex-shrink-0 self-end px-3 pb-3 @md:pl-0 text-xs">{external}</div>
        </div>
      </div>
    )
  }
  return (
    <Link
      to={to}
      state={{ from }}
      title={title}
      className="@container block rounded-lg p-3 border hover:border-indigo-500 transition-colors"
      style={cardStyle}
    >
      {card}
    </Link>
  )
}

/**
 * A GameRow while it loads: the same box, lines and container queries, with
 * placeholders for the text (put it in a LoadingRegion). `external` mirrors a
 * row with a link beside it; `metaLines` 2 for a `meta` that takes two lines
 * in a narrow card (the game list: the opening on a line of its own below
 * 36rem of card width).
 */
export function GameRowSkeleton({
  variant = 'card',
  large = false,
  external = false,
  metaLines = 1,
}: {
  variant?: 'card' | 'compact'
  large?: boolean
  external?: boolean
  metaLines?: 1 | 2
}) {
  if (variant === 'compact') {
    return (
      <div aria-hidden className="rounded px-2 py-1.5 text-xs flex items-center justify-between gap-3">
        <SkeletonText className="w-44" />
        <SkeletonText className="w-24 shrink-0" />
      </div>
    )
  }
  const card = (
    <>
      <div className="flex justify-between items-center gap-x-3">
        <div className={`flex items-center gap-2 min-w-0 flex-1 ${large ? 'h-7' : 'h-6'}`}>
          <Skeleton className={`shrink-0 rounded-full ${large ? 'size-[18px]' : 'size-4'}`} />
          <SkeletonText className="text-sm w-64" />
        </div>
        <SkeletonText className="text-sm w-14 shrink-0" />
      </div>
      <div
        className={`flex flex-col gap-0.5 @md:flex-row @md:justify-between @md:gap-3 text-xs mt-1 ${large ? 'ml-7' : 'ml-6'}`}
      >
        <div className="min-w-0 flex-1">
          <SkeletonText className="w-56" />
          {metaLines === 2 && <SkeletonText className="w-44 @xl:hidden" />}
        </div>
        <SkeletonText className="w-16 shrink-0" />
      </div>
    </>
  )
  const cardStyle = { background: 'var(--bg-card)', borderColor: 'var(--border)' }
  if (external) {
    return (
      <div aria-hidden className="@container rounded-lg border" style={cardStyle}>
        <div className="flex flex-col @md:flex-row @md:items-end">
          <div className="flex-1 min-w-0 p-3 pb-1 @md:pb-3">{card}</div>
          <div className="flex-shrink-0 self-end px-3 pb-3 @md:pl-0 text-xs">
            <SkeletonText className="w-24" />
          </div>
        </div>
      </div>
    )
  }
  return (
    <div aria-hidden className="@container rounded-lg p-3 border" style={cardStyle}>
      {card}
    </div>
  )
}
