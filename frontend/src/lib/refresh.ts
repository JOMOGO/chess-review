import type { QueryClient } from '@tanstack/react-query'

// Query keys are [name, playerId, ...filters], except ['game', gameId]
// (one game, no player id), ['players'] (every player) and the polls ['importStatus', ...] and
// ['health'], which this never touches (invalidating them from inside the
// import poll would make it refetch itself in a loop).
const POLLS = new Set(['importStatus', 'health'])
// Cheap counts that move while games are downloaded. 'players' is the list
// of every player (import page), keyed without a player id.
const COUNTS = new Set(['player', 'games', 'players'])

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
      // The player list holds this player's counts and last import date.
      if (name === 'game' || name === 'players') return true
      return pid === playerId
    },
  })
}
