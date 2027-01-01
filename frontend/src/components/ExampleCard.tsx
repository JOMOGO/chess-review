import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import ClassificationBadge from './ClassificationBadge'
import ResultBadge from './ResultBadge'
import { SkeletonCard, SkeletonText } from './Skeleton'
import { formatDate, formatMoveLoss } from '../lib/format'

export interface ExampleMove {
  ply: number
  san: string
  classification: string | null
  cp_loss: number | null
  /** Evals before and after the move, your point of view (see formatMoveLoss). */
  user_eval_before?: number | null
  user_eval_after?: number | null
  opening_name: string | null
  user_result: string
  played_at: string | null
}

/** "12. Nf3" / "12... Nc6" for a move at `ply`. */
function moveText(ply: number, san: string): string {
  return `${Math.floor((ply + 1) / 2)}${ply % 2 === 1 ? '.' : '...'} ${san}`
}

/**
 * One example move (a mistake you made), linking to the game review at
 * that move: move + classification + what it cost (pawns, or the mate it
 * allowed or missed), then the opening, the result and the date.
 * - `card` (Tactical Patterns): roomy card, result on the first line;
 * - `compact` (Phase page columns): tight two-line card.
 * `extra` (card only) adds a line under the opening and date, e.g. the time
 * spent on the move; `title` is the link's tooltip.
 */
export default function ExampleCard({
  ex,
  to,
  from,
  variant = 'card',
  extra,
  title,
}: {
  ex: ExampleMove
  to: string
  from: string
  variant?: 'card' | 'compact'
  extra?: ReactNode
  title?: string
}) {
  const date = formatDate(ex.played_at)
  if (variant === 'compact') {
    return (
      <Link
        to={to}
        state={{ from }}
        title={title}
        className="block rounded-md px-2 py-1.5 border hover:border-indigo-500 transition-colors"
        style={{ borderColor: 'var(--border)' }}
      >
        <div className="flex items-center gap-2">
          <span className="font-mono text-sm" style={{ color: 'var(--text-primary)' }}>
            {moveText(ex.ply, ex.san)}
          </span>
          {ex.classification && <ClassificationBadge classification={ex.classification} size="xs" />}
          {ex.cp_loss != null && (
            <span className="text-[11px] font-mono ml-auto" style={{ color: 'var(--text-muted)' }}>
              {formatMoveLoss(ex.cp_loss, ex.user_eval_before, ex.user_eval_after, 2)}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2 mt-0.5 text-[11px]" style={{ color: 'var(--text-muted)' }}>
          <span className="truncate flex-1 min-w-0">{ex.opening_name ?? '?'}</span>
          <ResultBadge result={ex.user_result} className="shrink-0" />
          <span className="shrink-0 whitespace-nowrap">{date}</span>
        </div>
      </Link>
    )
  }
  return (
    <Link
      to={to}
      state={{ from }}
      title={title}
      className="block rounded-lg p-3 border hover:border-indigo-500 transition-colors"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <div className="flex justify-between items-center gap-x-3">
        <div className="flex items-center gap-x-3 gap-y-1 flex-wrap min-w-0">
          <span className="font-mono text-sm" style={{ color: 'var(--text-primary)' }}>
            {moveText(ex.ply, ex.san)}
          </span>
          {ex.classification && <ClassificationBadge classification={ex.classification} />}
          {ex.cp_loss != null && (
            <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
              {formatMoveLoss(ex.cp_loss, ex.user_eval_before, ex.user_eval_after, 1)}
            </span>
          )}
        </div>
        <ResultBadge result={ex.user_result} className="text-sm shrink-0" />
      </div>
      <div className="flex justify-between gap-3 text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
        <span className="min-w-0">{ex.opening_name ?? '?'}</span>
        <span className="shrink-0 whitespace-nowrap">{date}</span>
      </div>
      {extra && (
        <div className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>
          {extra}
        </div>
      )}
    </Link>
  )
}

/** An ExampleCard while it loads: the same box and lines (put it in a
 * LoadingRegion); `extra` for a card that will have an extra line. */
export function ExampleCardSkeleton({
  variant = 'card',
  extra = false,
}: {
  variant?: 'card' | 'compact'
  extra?: boolean
}) {
  if (variant === 'compact') {
    return (
      <div aria-hidden className="rounded-md px-2 py-1.5 border" style={{ borderColor: 'var(--border)' }}>
        <div className="flex items-center gap-2">
          <SkeletonText className="text-sm w-20" />
          <SkeletonText className="text-[11px] w-10 ml-auto" />
        </div>
        <div className="flex items-center gap-2 mt-0.5">
          <SkeletonText className="text-[11px] w-36" />
          <SkeletonText className="text-[11px] w-14 ml-auto" />
        </div>
      </div>
    )
  }
  return (
    <SkeletonCard className="p-3">
      <div className="flex justify-between items-center gap-x-3">
        <SkeletonText className="text-sm w-44" />
        <SkeletonText className="text-sm w-10" />
      </div>
      <div className="flex justify-between gap-3 mt-1">
        <SkeletonText className="text-xs w-52" />
        <SkeletonText className="text-xs w-16" />
      </div>
      {extra && <SkeletonText className="text-xs w-72 mt-1" />}
    </SkeletonCard>
  )
}
