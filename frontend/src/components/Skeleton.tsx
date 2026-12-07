import type { CSSProperties, ReactNode } from 'react'

/*
 * Loading placeholders in the shape of the content (frontend/CLAUDE.md,
 * "Loading placeholders"). A page shows them only while a query that comes
 * before its content has no data yet (`isLoading`), never on a background
 * refetch. Build them from the same layout classes as the loaded content
 * (the same grid, card-grid and --card-min, the same card padding and text
 * sizes), so the page takes about the same room before and after.
 *
 * The region (LoadingRegion) appears only after 150 ms (`.skeleton-region`
 * in index.css): a local answer usually comes sooner, and a placeholder that
 * blinks for one frame is worse than none. Its room is taken from the first
 * frame, so nothing jumps either way. The blocks pulse softly, not under
 * prefers-reduced-motion.
 */

/**
 * The part of a page that is loading: a status region whose visually hidden
 * text (`label`, the words the page showed before, e.g. "Loading...") a
 * screen reader reads; the placeholders inside are hidden from it.
 * `className` lays the region out like the content it stands for.
 */
export function LoadingRegion({
  label = 'Loading…',
  className = '',
  style,
  children,
}: {
  label?: string
  className?: string
  style?: CSSProperties
  children: ReactNode
}) {
  return (
    <div role="status" className={`skeleton-region ${className}`} style={style}>
      <span className="sr-only">{label}</span>
      {children}
    </div>
  )
}

/** A block in the place of something loading; size and shape from `className`. */
export function Skeleton({ className = '', style }: { className?: string; style?: CSSProperties }) {
  return <span aria-hidden className={`skeleton block ${className}`} style={style} />
}

/**
 * One line of text: as high as a line at the font size in `className`
 * (`text-sm`, `text-2xl font-bold`, ...), with a bar of 60% of it; the width
 * from `className` too (`w-24`, `w-2/3`).
 */
export function SkeletonText({ className = '', style }: { className?: string; style?: CSSProperties }) {
  // Never wider than its box, unless the caller caps it itself.
  const cap = /(^|\s)max-w-/.test(className) ? '' : 'max-w-full'
  return (
    <span aria-hidden className={`flex items-center h-[1lh] ${cap} ${className}`} style={style}>
      <span className="skeleton block w-full h-[0.6lh]" />
    </span>
  )
}

/** A card like the pages' cards (rounded, bordered, the card surface), for placeholders. */
export function SkeletonCard({
  className = '',
  style,
  children,
}: {
  className?: string
  style?: CSSProperties
  children?: ReactNode
}) {
  return (
    <div
      aria-hidden
      className={`rounded-lg border ${className}`}
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', ...style }}
    >
      {children}
    </div>
  )
}

/**
 * A figure card: a label and a number (the stat cards of Accuracy, the
 * dashboard, Endgames ...). The text sizes and padding follow the real card.
 */
export function StatCardSkeleton({
  className = 'p-4',
  label = 'text-sm',
  value = 'text-2xl font-bold',
  sub,
}: {
  className?: string
  /** Text classes of the label line, with its width. */
  label?: string
  /** Text classes of the number, with its margin. */
  value?: string
  /** Text classes of a line under the number, if the card has one. */
  sub?: string
}) {
  return (
    <SkeletonCard className={className}>
      <SkeletonText className={`w-24 ${label}`} />
      <SkeletonText className={`w-16 ${value}`} />
      {sub && <SkeletonText className={`w-28 ${sub}`} />}
    </SkeletonCard>
  )
}

/** A chessboard's square: a faint 8 x 8 checker, so it reads as a board
 * and not as a solid block. Its size from `className` / `style`. */
export function BoardSkeleton({ className = '', style }: { className?: string; style?: CSSProperties }) {
  return <span aria-hidden className={`skeleton skeleton-board block ${className}`} style={style} />
}

/** A chart's card at the chart's own height (`className` holds the height classes). */
export function ChartSkeleton({ className = '', style }: { className?: string; style?: CSSProperties }) {
  return (
    <SkeletonCard className={`p-4 ${className}`} style={style}>
      <ChartAreaSkeleton className="h-full w-full" />
    </SkeletonCard>
  )
}

/** The plot area of a chart, without a card (size from `className` / `style`).
 * Fainter than a line of text: a large area at full tone reads as something
 * that is there. */
export function ChartAreaSkeleton({ className = '', style }: { className?: string; style?: CSSProperties }) {
  return (
    <span aria-hidden className={`block opacity-40 ${className}`} style={style}>
      <Skeleton className="h-full w-full rounded-md" />
    </span>
  )
}
