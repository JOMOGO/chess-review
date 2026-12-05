import { useLocation } from 'react-router-dom'
import type { GameMove, TimeClassFilter, TimeRange } from '../api/client'

/** Your moves that count as an error: what the game review steps through
 * with "next/previous error" and marks on the eval chart. */
export const ERROR_CLASSES = ['inaccuracy', 'mistake', 'blunder', 'miss'] as const

export function isUserError(m: Pick<GameMove, 'is_user_move' | 'classification'>): boolean {
  return m.is_user_move && (ERROR_CLASSES as readonly string[]).includes(m.classification ?? '')
}

/**
 * Where the review opens (`?ply=` of /games/:id). A number is the position
 * after that many plies. The symbolic targets are resolved once the game is
 * loaded (see `resolvePly`):
 * - 'first-error': the position before your first error, else the start;
 * - 'opening': the position before your first error in the opening phase,
 *   else the last position of the opening phase.
 */
export type PlyTarget = number | 'first-error' | 'opening'

/** The position *before* a move: where you had to find something better. */
export function beforeMove(movePly: number): number {
  return Math.max(0, movePly - 1)
}

export function gameHref(gameId: string, ply?: PlyTarget): string {
  if (ply === undefined || ply === 0) return `/games/${gameId}`
  return `/games/${gameId}?ply=${ply}`
}

export function parsePlyTarget(raw: string | null): PlyTarget {
  if (raw === 'first-error' || raw === 'opening') return raw
  const n = Number.parseInt(raw ?? '', 10)
  return Number.isFinite(n) && n > 0 ? n : 0
}

/** A ply target as a ply of this game (0..moves.length). */
export function resolvePly(target: PlyTarget, moves: GameMove[]): number {
  if (typeof target === 'number') return Math.min(target, moves.length)
  if (target === 'first-error') {
    const err = moves.find(isUserError)
    return err ? beforeMove(err.ply) : 0
  }
  const opening = moves.filter((m) => m.phase === 'opening')
  const err = opening.find(isUserError)
  if (err) return beforeMove(err.ply)
  return opening.length ? opening[opening.length - 1].ply : 0
}

/** The current page with its query string: where "Back" in the game review
 * returns to, selection included. Pass it as `state={{ from }}`. */
export function useFromHere(): string {
  const { pathname, search } = useLocation()
  return pathname + search
}

/**
 * Add the app-wide range and tempo to an in-app link to the game list, so
 * the list shows the games the analysis rests on. Other links, external
 * links and links that already carry them are returned unchanged.
 */
export function withScope(href: string, range: TimeRange, timeClass: TimeClassFilter): string {
  const [path, query = ''] = href.split('?')
  if (!/^\/players\/[^/]+\/games$/.test(path)) return href
  const params = new URLSearchParams(query)
  if (range !== 'all' && !params.has('range')) params.set('range', range)
  if (timeClass !== 'all' && !params.has('time')) params.set('time', timeClass)
  const qs = params.toString()
  return qs ? `${path}?${qs}` : path
}

/** What the Practice page filters on (its URL parameters). Without `mode`
 * it opens on Today's 10, or on free practice when a filter is given. */
export interface PracticeSelection {
  mode?: 'today' | 'free'
  motif?: string
  phase?: string
  /** Exact opening name, with the colour you played it with. */
  opening?: string
  color?: string
}

/** The Practice page, on Today's 10 or with a filter ("Practice these"). */
export function practiceHref(playerId: string, selection: PracticeSelection = {}): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(selection)) {
    if (value) params.set(key, value)
  }
  const qs = params.toString()
  return `/players/${playerId}/practice${qs ? `?${qs}` : ''}`
}
