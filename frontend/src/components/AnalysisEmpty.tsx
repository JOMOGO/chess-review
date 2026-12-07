import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useAnalysisCoverage, usePlayerProviders } from '../lib/usePlayerData'
import { providersName } from '../lib/provider'

/**
 * What an analysis page shows when its (successful) query came back empty.
 * Says why: nothing imported yet, nothing analysed yet (and whether that is
 * still running), or, when there are analysed games, the page's own
 * `children` message about the selected range/tempo/threshold.
 */
export default function AnalysisEmpty({
  playerId,
  children,
}: {
  playerId: string
  children: ReactNode
}) {
  const { totalGames, analyzedGames, importRunning, isLoading, isError } =
    useAnalysisCoverage(playerId)
  const providers = usePlayerProviders(playerId)

  if (isLoading) return null
  // Can't tell why: fall back to the page's own message.
  if (isError || totalGames === undefined || analyzedGames === undefined) {
    return <Muted>{children}</Muted>
  }

  if (totalGames === 0) {
    return importRunning ? (
      <Muted>
        Your games are still being downloaded
        {providers ? ` from ${providersName(providers)}` : ''}. This page fills
        in once they have been analyzed.
      </Muted>
    ) : (
      <Muted>
        No games imported yet, so there is nothing to show here.{' '}
        <Link to={`/players/${playerId}`} className="text-indigo-400 hover:text-indigo-300">
          Go to the dashboard
        </Link>{' '}
        to import your games.
      </Muted>
    )
  }

  if (analyzedGames === 0) {
    return importRunning ? (
      <Muted>
        Your games are being analyzed right now. This page fills in as games
        finish; the progress panel at the top right shows how far it is.
      </Muted>
    ) : (
      <Muted>
        None of your {totalGames} games has been analyzed yet, so there is
        nothing to show here. Analysis runs by itself while Stockfish is
        available; the status panel at the top right says if it isn&apos;t.
      </Muted>
    )
  }

  return <Muted>{children}</Muted>
}

function Muted({ children }: { children: ReactNode }) {
  return <p style={{ color: 'var(--text-muted)' }}>{children}</p>
}
