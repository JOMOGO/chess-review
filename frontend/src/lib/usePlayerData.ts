import { useEffect, useReducer } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getImportStatus, getPlayer, listGames, type Provider } from '../api/client'
import { getStoredImport, getStoredPlayer, onImportChanged, onPlayerChanged } from './storage'
import { playerProviders } from './provider'

/** The player record. One query key for every page that needs it. */
export function usePlayer(playerId: string | undefined) {
  return useQuery({
    queryKey: ['player', playerId],
    queryFn: () => getPlayer(playerId!),
    enabled: !!playerId,
  })
}

/**
 * Where this player's games come from: the sources of its accounts (one, or
 * chess.com and Lichess), from the player record, or from the stored player
 * while that loads (a stored player without a provider is a chess.com
 * player). Undefined while unknown, so texts can stay neutral instead of
 * naming the wrong source. Name them with `providersName`.
 */
export function usePlayerProviders(playerId: string | undefined): Provider[] | undefined {
  const player = usePlayer(playerId)
  const saved = useStoredPlayer()
  if (player.data) return playerProviders(player.data)
  if (playerId && saved?.id === playerId) return playerProviders(saved)
  return undefined
}

/**
 * Whether an import/analysis job for this player is being followed right
 * now. The ImportToast is the one place that polls the job; this only reads
 * the stored import it keeps up to date (and clears when the job ends).
 */
export function useImportRunning(playerId: string | undefined): boolean {
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  useEffect(() => onImportChanged(rerender), [])
  return !!playerId && getStoredImport()?.playerId === playerId
}

/** The stored (last used) player, kept in sync with storage. */
export function useStoredPlayer() {
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  useEffect(() => onPlayerChanged(rerender), [])
  return getStoredPlayer()
}

/**
 * How far this player's games are: imported at all, analysed at all, and
 * whether a job is running. Lets a page that came back empty say why
 * (nothing imported, nothing analysed yet, or just nothing in this
 * range/tempo) instead of a bare "No data yet".
 */
export function useAnalysisCoverage(playerId: string | undefined) {
  const player = usePlayer(playerId)
  const analyzed = useQuery({
    queryKey: ['games', playerId, 'analyzedCount'],
    queryFn: async () => (await listGames(playerId!, { analyzed: true, limit: 1 })).total,
    enabled: !!playerId,
  })
  const importRunning = useImportRunning(playerId)
  return {
    totalGames: player.data?.total_games_imported,
    analyzedGames: analyzed.data,
    importRunning,
    isLoading: player.isLoading || analyzed.isLoading,
    isError: player.isError || analyzed.isError,
  }
}

/**
 * The player's most recent import job, fetched once (no polling: the
 * ImportToast polls a running job and refreshes this when it ends). Only
 * used to explain an empty dashboard, e.g. that the last import failed.
 */
export function useLastImport(playerId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: ['lastImport', playerId],
    queryFn: () => getImportStatus(playerId!),
    enabled: !!playerId && enabled,
  })
}
