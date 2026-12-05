/**
 * Cross-page formatting helpers. These are repeated in every page that lists
 * games or shows result/colour info; keep the shapes consistent here so
 * future styling changes only need to touch one place.
 */

import { TIME_CLASSES, type TimeClass } from '../api/client'

export type UserResult = 'win' | 'loss' | 'draw'

/** Readable name of a tempo ("Classical"); anything unknown as is. */
const TIME_CLASS_LABELS: Record<TimeClass, string> = {
  bullet: 'Bullet',
  blitz: 'Blitz',
  rapid: 'Rapid',
  classical: 'Classical',
  daily: 'Daily',
}

export function timeClassLabel(timeClass: string): string {
  return (TIME_CLASSES as string[]).includes(timeClass)
    ? TIME_CLASS_LABELS[timeClass as TimeClass]
    : timeClass
}

/** Compact result icon used in game lists. */
export function resultIcon(result: string): string {
  switch (result) {
    case 'win':
      return '✓'
    case 'loss':
      return '✕'
    default:
      return '½'
  }
}

/**
 * Theme colour (a CSS variable from index.css) for a result string. Draws
 * use the secondary text colour so they don't compete with wins/losses.
 */
export function resultColor(result: string): string {
  switch (result) {
    case 'win':
      return 'var(--result-win)'
    case 'loss':
      return 'var(--result-loss)'
    default:
      return 'var(--result-draw)'
  }
}

/** Tinted background behind a result pill (see ResultBadge). */
export function resultBackground(result: string): string {
  switch (result) {
    case 'win':
      return 'var(--result-win-bg)'
    case 'loss':
      return 'var(--result-loss-bg)'
    default:
      return 'var(--result-draw-bg)'
  }
}

/** Pieces icon for a colour string ('white' or 'black'). */
export function colorIcon(color: string): string {
  return color === 'white' ? '♔' : '♚'
}

/** Human label for a result string. */
export function resultLabel(result: string): string {
  switch (result) {
    case 'win':
      return 'Win'
    case 'loss':
      return 'Loss'
    default:
      return 'Draw'
  }
}

/** The result as a short sentence from the user's side ("You won"). */
export function resultPhrase(result: string): string {
  switch (result) {
    case 'win':
      return 'You won'
    case 'loss':
      return 'You lost'
    default:
      return 'Draw'
  }
}

/** Readable label for a stored game-ending reason (see `Termination`). */
const TERMINATION_LABELS: Record<string, string> = {
  checkmate: 'Checkmate',
  resignation: 'Resignation',
  timeout: 'On time',
  abandoned: 'Abandoned',
  stalemate: 'Stalemate',
  agreement: 'Agreement',
  repetition: 'Repetition',
  insufficient_material: 'Insufficient material',
  fifty_move: '50-move rule',
  timeout_vs_insufficient: 'Time vs insufficient material',
  unknown: 'Unknown',
}

export function terminationLabel(reason: string): string {
  return TERMINATION_LABELS[reason] ?? reason.replace(/_/g, ' ')
}

/**
 * An eval in centipawns from your point of view, as the app shows it:
 * "+3.1" / "−0.4"; a forced mate as "M4" (you mate) or "−M4" (you are
 * mated); a checkmated position as "#" / "−#"; a tablebase win without a
 * known distance to mate (±8000) as "TB win" / "TB loss". "—" for no eval.
 */
export function formatUserEval(cp: number | null | undefined): string {
  if (cp == null) return '—'
  const minus = '−'
  const abs = Math.abs(cp)
  if (abs >= 10000) return cp > 0 ? '#' : `${minus}#`
  if (abs === 8000) return cp > 0 ? 'TB win' : 'TB loss'
  if (abs > 8000) {
    const n = Math.max(1, Math.round((10000 - abs) / 10))
    return `${cp > 0 ? '' : minus}M${n}`
  }
  const v = cp / 100
  return `${v > 0 ? '+' : v < 0 ? minus : ''}${Math.abs(v).toFixed(1)}`
}

/** A clock reading or a duration in milliseconds as m:ss ("1:05"). */
export function formatClock(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000))
  const m = Math.floor(s / 60)
  return `${m}:${(s % 60).toString().padStart(2, '0')}`
}

/** Time spent on a move: "0.8s" under 10 seconds, "12s" under a minute, else m:ss. */
export function formatSpent(ms: number): string {
  if (ms < 10_000) return `${(ms / 1000).toFixed(1)}s`
  if (ms < 60_000) return `${Math.round(ms / 1000)}s`
  return formatClock(ms)
}

/** A date for an example card; empty when unknown. */
export function formatDate(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleDateString() : ''
}

/** When something comes up: "in 8 minutes (5 Dec 2026, 14:32)". `now` is
 * when the answer it comes from was fetched (Practice). */
export function formatDueIn(iso: string, now: number): string {
  const due = new Date(iso)
  const minutes = Math.round((due.getTime() - now) / 60_000)
  const rtf = new Intl.RelativeTimeFormat('en', { numeric: 'auto' })
  let rel: string
  if (minutes < 1) rel = 'any moment now'
  else if (minutes < 60) rel = rtf.format(minutes, 'minute')
  else if (minutes < 48 * 60) rel = rtf.format(Math.round(minutes / 60), 'hour')
  else rel = rtf.format(Math.round(minutes / 1440), 'day')
  const abs = due.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
  return `${rel} (${abs})`
}

/** The practice streak in words: "3 days in a row (best 7)". */
export function streakText(streak: { current: number; longest: number }): string {
  if (streak.longest === 0) return 'No streak yet'
  const days = `${streak.current} day${streak.current === 1 ? '' : 's'} in a row`
  return streak.longest > streak.current ? `${days} (best ${streak.longest})` : days
}
