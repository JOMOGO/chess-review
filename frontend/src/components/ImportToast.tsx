import { useEffect, useState, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getImportStatus, getHealth, retryEngine, startImport } from '../api/client'
import type { ImportStatus } from '../api/client'
import { getStoredImport, getStoredPlayer, setStoredImport, onImportChanged, isToastVisible, setToastVisible } from '../lib/storage'
import type { StoredImport } from '../lib/storage'
import { invalidatePlayerData } from '../lib/refresh'

// While a job runs, refresh what's on screen at a calm pace instead of on
// every 1-second poll: game counts and lists at most every 10 s (only when
// more games were downloaded), everything incl. the analysis pages at most
// every 30 s (only when more games finished analysis). When the job ends
// everything is refreshed.
const COUNTS_REFRESH_MS = 10_000
const ANALYSIS_REFRESH_MS = 30_000

interface RefreshMark {
  jobId: string | null
  at: number
  value: number
}

// A job that reached done/failed. Kept in component state so the result
// (and any error) stays on screen after the stored import is cleared.
interface FinishedJob {
  playerId: string
  full: boolean
  status: ImportStatus
}

export default function ImportToast() {
  const [stored, setStored] = useState<StoredImport | null>(getStoredImport)
  const [visible, setVisible] = useState(isToastVisible)
  const [finished, setFinished] = useState<FinishedJob | null>(null)
  const [retrying, setRetrying] = useState(false)
  const [retryError, setRetryError] = useState<string | null>(null)
  const queryClient = useQueryClient()
  const prevPositions = useRef(0)
  const prevTime = useRef(0)
  // Tracks which job the baseline above belongs to. When stored.jobId
  // changes, the speed-calc effect notices and re-anchors the baseline
  // to "now" so the first measurement of a new job isn't computed
  // against the previous job's time window.
  const trackedJobId = useRef<string | null>(null)

  useEffect(() => onImportChanged(() => {
    const next = getStoredImport()
    setStored(next)
    setVisible(isToastVisible())
    if (next) setFinished(null)  // a new job replaces the old result
  }), [])

  const query = useQuery({
    // jobId in the key: a new job must not reuse the previous job's cached
    // final status (that would end the new one immediately).
    queryKey: ['importStatus', stored?.playerId, stored?.jobId],
    queryFn: async () => {
      const { playerId, jobId, full = false } = stored!
      const s = await getImportStatus(playerId)
      // A newer job was stored while this request was in flight (e.g. the
      // on-open import replacing a leftover entry): leave it alone.
      if (getStoredImport()?.jobId !== jobId) return s
      // When the job ends (done or failed), keep a copy for display and
      // clear the stored import right away, so the auto-import and Force
      // import are never blocked by a finished job. A failure or a warning
      // pops the toast open even if it was minimized.
      if (s && (s.status === 'done' || s.status === 'failed')) {
        setFinished({ playerId, full, status: s })
        setRetryError(null)
        setStoredImport(null)
        if (s.status === 'failed' || s.error) setToastVisible(true)
        // Every page of this player may have changed: counts, lists and all
        // analysis (accuracy, recommendations, openings, ...).
        invalidatePlayerData(queryClient, playerId, 'all')
      }
      return s
    },
    enabled: !!stored,
    refetchInterval: (q) => {
      const s = q.state.data?.status
      if (s === 'done' || s === 'failed') return false
      return 1000
    },
  })

  // The one ongoing health poll of the app: every 10 s, every second while
  // an engine retry is downloading/starting Stockfish.
  const healthQuery = useQuery({
    queryKey: ['health'],
    queryFn: getHealth,
    refetchInterval: (q) => {
      const e = q.state.data?.engine_state
      return e === 'downloading' || e === 'starting' ? 1000 : 10000
    },
  })
  const [engineRetryError, setEngineRetryError] = useState<string | null>(null)
  const engineRetried = useRef(false)
  const retryEngineNow = () => {
    setEngineRetryError(null)
    engineRetried.current = true
    retryEngine()
      .then(() => queryClient.invalidateQueries({ queryKey: ['health'] }))
      .catch((e: unknown) => setEngineRetryError(e instanceof Error ? e.message : 'Could not retry'))
  }

  const status = query.data
  const health = healthQuery.data

  // Once a retry got the engine running, the backend queues analysis of the
  // games that were waiting for it. Show that job like any other.
  const engineState = health?.engine_state
  useEffect(() => {
    if (!engineRetried.current || engineState !== 'ready') return
    engineRetried.current = false
    const saved = getStoredPlayer()
    if (!saved || getStoredImport()) return
    getImportStatus(saved.id)
      .then((s) => {
        if (s && (s.status === 'pending' || s.status === 'running') && !getStoredImport()) {
          setStoredImport({ playerId: saved.id, jobId: s.id })
        }
      })
      .catch(() => { /* the next import shows it anyway */ })
  }, [engineState])

  const isDone = status?.status === 'done'
  const isFailed = status?.status === 'failed'
  const isActive = stored && status && !isDone && !isFailed

  const storedPlayerId = stored?.playerId
  const storedJobId = stored?.jobId
  const importedGames = status?.imported_games
  const analyzedGames = status?.analyzed_games
  const analyzedPositions = status?.analyzed_positions
  // Changes on every poll, so the throttle below gets a chance each second
  // to catch up on a change it held back.
  const polledAt = query.dataUpdatedAt

  const countsMark = useRef<RefreshMark>({ jobId: null, at: 0, value: 0 })
  const analysisMark = useRef<RefreshMark>({ jobId: null, at: 0, value: 0 })
  useEffect(() => {
    if (!storedPlayerId || !storedJobId || importedGames === undefined || analyzedGames === undefined) return
    const now = Date.now()
    const due = (mark: RefreshMark, value: number, interval: number) => {
      if (mark.jobId !== storedJobId) {
        // A new job: start from its current counters, nothing changed yet.
        Object.assign(mark, { jobId: storedJobId, at: now, value })
        return false
      }
      if (value === mark.value || now - mark.at < interval) return false
      Object.assign(mark, { at: now, value })
      return true
    }
    if (due(countsMark.current, importedGames, COUNTS_REFRESH_MS)) {
      invalidatePlayerData(queryClient, storedPlayerId, 'counts')
    }
    if (due(analysisMark.current, analyzedGames, ANALYSIS_REFRESH_MS)) {
      // 'all': game lists show which games are analysed, so they move too.
      invalidatePlayerData(queryClient, storedPlayerId, 'all')
    }
  }, [polledAt, importedGames, analyzedGames, storedPlayerId, storedJobId, queryClient])

  // A clean "done" disappears by itself; failures and warnings stay until
  // dismissed.
  useEffect(() => {
    if (finished?.status.status === 'done' && !finished.status.error) {
      const t = setTimeout(() => setFinished(null), 8000)
      return () => clearTimeout(t)
    }
  }, [finished])

  const retry = () => {
    if (!finished) return
    const { playerId, full } = finished
    setRetrying(true)
    setRetryError(null)
    startImport(playerId, { full })
      .then(({ job_id }) => setStoredImport({ playerId, jobId: job_id, full }))
      .catch((e: unknown) => setRetryError(e instanceof Error ? e.message : 'Could not start the import'))
      .finally(() => setRetrying(false))
  }

  // Calculate speed (positions/sec). Single effect handles both
  // "anchor baseline on a new job" and "compute delta on each tick" so we
  // never accidentally measure against the wrong job's window — that bug
  // showed up as ~0.2 pos/s when the app had been open for a long time
  // before the import was kicked off.
  const [speed, setSpeed] = useState(0)
  useEffect(() => {
    if (!analyzedPositions) return
    const now = Date.now()
    const jobId = storedJobId ?? null
    if (trackedJobId.current !== jobId) {
      trackedJobId.current = jobId
      prevTime.current = now
      prevPositions.current = analyzedPositions
      return
    }
    const dt = (now - prevTime.current) / 1000
    const dp = analyzedPositions - prevPositions.current
    if (dt > 0 && dp > 0) {
      setSpeed(Math.round(dp / dt * 10) / 10)
    }
    prevPositions.current = analyzedPositions
    prevTime.current = now
  }, [analyzedPositions, storedJobId])

  const importing = status && status.total_games > 0 && status.imported_games < status.total_games
  const analyzing = status && status.analyzed_positions > 0 || (status && status.analyzed_games > 0)

  // Overall progress: weighted average of import (30%) and analysis (70%)
  const importPct = status && status.total_games > 0
    ? status.imported_games / status.total_games : 0
  const analysisPct = status && status.total_positions > 0
    ? status.analyzed_positions / status.total_positions : 0
  const progress = status && status.total_games > 0
    ? Math.round((importing ? importPct * 30 + analysisPct * 70 : analysisPct * 100))
    : status && status.total_games > 0
      ? Math.round((status.imported_games / status.total_games) * 100)
      : 0

  // ETA calculation
  const remaining = analyzing && speed > 0 && status
    ? Math.round((status.total_positions - status.analyzed_positions) / speed)
    : 0
  const etaStr = remaining > 0
    ? remaining > 3600
      ? `~${Math.round(remaining / 3600)}h left`
      : remaining > 60
        ? `~${Math.round(remaining / 60)}m left`
        : `~${remaining}s left`
    : ''

  const engineOk = health?.engine && health.engine !== 'unavailable'
  const engineBusy = health?.engine_state === 'downloading' || health?.engine_state === 'starting'
  const engineLabel = engineOk
    ? health!.engine
    : health?.engine_state === 'downloading'
      ? 'Downloading Stockfish…'
      : health?.engine_state === 'starting'
        ? 'Starting Stockfish…'
        : 'Engine unavailable'

  // Nothing to show
  if (!stored && !finished && engineOk) return null
  if (!stored && !finished && !health) return null

  // Minimized — don't render (navbar icon handles reopening)
  if (!visible && (stored || finished)) return null

  const result = !stored ? finished?.status : undefined

  return (
    <div className="fixed top-16 right-4 bg-[#16162a] border border-gray-700 rounded-lg shadow-xl p-3 w-80 z-50 space-y-2">
      {/* Engine status */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 text-xs">
          <span className={`w-2 h-2 rounded-full ${
            engineOk ? 'bg-green-500' : engineBusy ? 'bg-amber-400 animate-pulse' : 'bg-red-500'}`} />
          <span className="text-gray-400">{engineLabel}</span>
        </div>
        {stored && (
          <button onClick={() => setToastVisible(false)}
            className="text-gray-500 hover:text-white text-xs" title="Minimize">✕</button>
        )}
        {result && (
          <button onClick={() => setFinished(null)}
            className="text-gray-500 hover:text-white text-xs" title="Dismiss">✕</button>
        )}
      </div>

      {/* Engine missing: why, and a way to try again without restarting */}
      {health && !engineOk && !engineBusy && (
        <div>
          <p className="text-red-400 text-xs">
            {health.engine_error || 'The Stockfish engine is not running.'}
          </p>
          <p className="text-gray-500 text-[11px] mt-0.5">
            Games can still be imported; they are analyzed once the engine works.
          </p>
          <button onClick={retryEngineNow}
            className="mt-1.5 px-2 py-1 border border-gray-600 rounded text-xs text-gray-300
                       hover:border-indigo-500 hover:text-white transition-colors">
            ↻ Try again
          </button>
          {engineRetryError && <p className="text-red-400/70 text-[10px] mt-1">{engineRetryError}</p>}
        </div>
      )}

      {/* Pending */}
      {stored && !status && (
        <div className="text-white text-sm font-medium flex items-center gap-1.5">
          ♟ Connecting to chess.com...
        </div>
      )}

      {/* Active job */}
      {isActive && (
        <>
          {/* Step 1: Download games from chess.com */}
          <StepBlock
            icon="♟"
            title="Download games"
            subtitle="Fetching from chess.com"
            current={status!.imported_games}
            total={status!.total_games}
            active={!!importing}
            done={!importing}
          />

          {/* Step 2: Stockfish analysis (runs concurrently).
              Once every imported game has entered analysis, switch to a
              "Finalizing..." label — analyzed_games + 1 would otherwise
              read "Game N+1 / N" which is nonsense, and the last in-flight
              tasks can take a minute to drain after the counter saturates.
            */}
          <StepBlock
            icon="♛"
            title="Stockfish analysis"
            subtitle={(() => {
              const speedSuffix = speed > 0 ? ` · ${speed} pos/s` : ''
              const finished =
                status!.imported_games > 0
                && status!.analyzed_games >= status!.imported_games
              if (finished) return `Finalizing${speedSuffix}`
              if (status!.analyzed_games > 0 || status!.analyzed_positions > 0) {
                const slash = status!.imported_games > 0
                  ? ' / ' + status!.imported_games : ''
                return `Game ${status!.analyzed_games + 1}${slash}${speedSuffix}`
              }
              return importing ? 'Starting soon...' : 'Starting...'
            })()}
            current={status!.analyzed_positions}
            total={status!.total_positions || 0}
            active={!isDone}
            done={isDone}
          />

          {/* Step 3: the deep pass re-runs the positions around big eval
              swings at a higher depth. It is slow (minutes for one game),
              so it gets its own counter instead of looking stuck. Its total
              grows as more games reach this stage. */}
          {(status!.deep_total_positions ?? 0) > 0 && (
            <StepBlock
              icon="♚"
              title="Deep analysis"
              subtitle={
                status!.deep_analyzed_positions < status!.deep_total_positions
                  ? `Critical positions at higher depth: ${status!.deep_analyzed_positions.toLocaleString()} of ${status!.deep_total_positions.toLocaleString()}`
                  : 'Critical positions re-checked at higher depth'
              }
              current={status!.deep_analyzed_positions}
              total={status!.deep_total_positions}
              active={status!.deep_analyzed_positions < status!.deep_total_positions}
              done={false}
            />
          )}

          {/* Source breakdown */}
          {analyzing && status!.analyzed_positions > 0 && (
            <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] pl-5">
              {status!.cache_hits > 0 && (
                <span className="text-green-400/80" title="Already in local database">
                  ⚡ {status!.cache_hits.toLocaleString()} cached
                </span>
              )}
              {status!.cloud_hits > 0 && (
                <span className="text-blue-400/80" title="Lichess cloud eval">
                  ☁ {status!.cloud_hits.toLocaleString()} cloud
                </span>
              )}
              {status!.tablebase_hits > 0 && (
                <span className="text-purple-400/80" title="Perfect endgame eval (≤7 pieces)">
                  ♚ {status!.tablebase_hits.toLocaleString()} tablebase
                </span>
              )}
              {status!.engine_hits > 0 && (
                <span className="text-orange-400/80" title="Computed by local Stockfish">
                  ♜ {status!.engine_hits.toLocaleString()} Stockfish
                </span>
              )}
            </div>
          )}

          {/* Progress bar + ETA */}
          <div>
            <div className="w-full bg-gray-700 rounded-full h-1.5">
              <div className="bg-indigo-500 h-1.5 rounded-full transition-all"
                style={{ width: `${progress}%` }} />
            </div>
            <div className="flex justify-between mt-1">
              <span className="text-[10px] text-gray-500">{progress}%</span>
              {etaStr && <span className="text-[10px] text-gray-500">{etaStr}</span>}
            </div>
          </div>
        </>
      )}

      {result?.status === 'failed' && (
        <div>
          <p className="text-red-400 text-xs">✕ {result.error || 'Import failed.'}</p>
          <button onClick={retry} disabled={retrying}
            className="mt-1.5 px-2 py-1 border border-gray-600 rounded text-xs text-gray-300
                       hover:border-indigo-500 hover:text-white disabled:opacity-40 transition-colors">
            ↻ Try again
          </button>
          {retryError && <p className="text-red-400/70 text-[10px] mt-1">{retryError}</p>}
        </div>
      )}

      {result?.status === 'done' && (
        <div className="bg-green-900/20 border border-green-800/30 rounded p-2">
          {result.total_games === 0 ? (
            <>
              <div className="flex items-center gap-1.5 text-green-400 text-sm font-medium">
                <span>✓</span> Up to date
              </div>
              <p className="text-green-400/70 text-xs mt-0.5">No new games on chess.com</p>
            </>
          ) : (
            <>
              <div className="flex items-center gap-1.5 text-green-400 text-sm font-medium">
                <span>✓</span> Analysis complete
              </div>
              <p className="text-green-400/70 text-xs mt-0.5">
                {result.imported_games} games · {result.analyzed_positions.toLocaleString()} positions
              </p>
              <div className="flex flex-wrap gap-x-3 text-[10px] mt-1">
                {result.cache_hits > 0 && <span className="text-green-400/60">⚡ {result.cache_hits.toLocaleString()} cached</span>}
                {result.cloud_hits > 0 && <span className="text-green-400/60">☁ {result.cloud_hits.toLocaleString()} cloud</span>}
                {result.tablebase_hits > 0 && <span className="text-green-400/60">♚ {result.tablebase_hits.toLocaleString()} tablebase</span>}
                <span className="text-green-400/60">♜ {result.engine_hits.toLocaleString()} Stockfish</span>
              </div>
            </>
          )}
          {result.error && (
            <p className="text-amber-400/90 text-xs mt-1.5">⚠ {result.error}</p>
          )}
        </div>
      )}
    </div>
  )
}

function StepBlock({ icon, title, subtitle, current, total, active, done }: {
  icon: string
  title: string
  subtitle: string
  current: number
  total: number
  active: boolean
  done: boolean
}) {
  const stateColor = done ? 'text-green-400' : active ? 'text-white' : 'text-gray-600'
  const subColor = done ? 'text-green-400/60' : active ? 'text-gray-400' : 'text-gray-600'

  return (
    <div className={`flex gap-2 ${done ? 'opacity-60' : ''}`}>
      <span className={`text-sm mt-0.5 ${stateColor}`}>
        {done ? '✓' : icon}
      </span>
      <div className="flex-1 min-w-0">
        <div className="flex items-center justify-between">
          <span className={`text-sm font-medium ${stateColor}`}>{title}</span>
          {total > 0 && (
            <span className={`text-xs font-mono ${active ? 'text-indigo-400' : 'text-gray-500'}`}>
              {current.toLocaleString()} / {total.toLocaleString()}
            </span>
          )}
        </div>
        <p className={`text-[11px] ${subColor}`}>{subtitle}</p>
      </div>
    </div>
  )
}
