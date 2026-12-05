import type { QueryClient } from '@tanstack/react-query'

// Query keys are [name, playerId, ...filters], except ['game', gameId]
// (one game, no player id) and the polls ['importStatus', ...] and
// ['health'], which this never touches (invalidating them from inside the
// import poll would make it refetch itself in a loop).
const POLLS = new Set(['importStatus', 'health'])
// Cheap counts that move while games are downloaded.
const COUNTS = new Set(['player', 'games'])

/**
 * Mark a player's cached data as stale so what is on screen refetches
 * (queries that aren't mounted just refetch the next time they are).
 *
 * - `counts`: the player record and game lists (total games, recent games).
 * - `all`: also everything computed from analysed games (accuracy,
 *   recommendations, openings, phases, motifs, endgames, single games, ...).
 */
export function invalidatePlayerData(
  queryClient: QueryClient,
  playerId: string,
  which: 'counts' | 'all' = 'all',
): Promise<void> {
  return queryClient.invalidateQueries({
    predicate: (query) => {
      const [name, pid] = query.queryKey
      if (typeof name !== 'string' || POLLS.has(name)) return false
      if (which === 'counts' && !COUNTS.has(name)) return false
      // A single game is keyed by game id only; refresh any that is cached.
      if (name === 'game') return true
      return pid === playerId
    },
  })
}
