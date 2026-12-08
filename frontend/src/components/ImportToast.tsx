import { useEffect, useState, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Info } from 'lucide-react'
import {
  cancelImport, getImportStatus, getHealth, isFinalJobStatus, retryEngine, startImport, startReanalysis,
} from '../api/client'
import type { ImportStatus, ReanalysisMode } from '../api/client'
import {
  getStoredImport, getStoredPlayer, setStoredImport, onImportChanged, isToastVisible, setToastVisible,
  suppressAutoImport, onPlayerRemoved,
} from '../lib/storage'
import type { StoredImport } from '../lib/storage'
import { invalidatePlayerData } from '../lib/refresh'
import { tint } from '../lib/palette'
import { formatTime } from '../lib/format'
import { providersName } from '../lib/provider'
import { usePlayerProviders } from '../lib/usePlayerData'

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

// The on-open check for new games found nothing: no new games, nothing left
// to analyze, no warning. Not worth a result card; the toast just goes away
// (a Force import that finds nothing still says "Up to date").
function isQuietAutoImport(stored: { auto?: boolean }, s: ImportStatus): boolean {
  return !!stored.auto && s.status === 'done' && !s.error
    && s.total_games === 0 && s.analyzed_positions === 0
}

// A job that reached done/failed/cancelled. Kept in component state so the result
// (and any error) stays on screen after the stored import is cleared.
interface FinishedJob {
  playerId: string
  full: boolean
  reanalysis?: ReanalysisMode
  status: ImportStatus
}

export default function ImportToast() {
  const [stored, setStored] = useState<StoredImport | null>(getStoredImport)
  const [visible, setVisible] = useState(isToastVisible)
  const [finished, setFinished] = useState<FinishedJob | null>(null)
  const [retrying, setRetrying] = useState(false)
  const [retryError, setRetryError] = useState<string | null>(null)
  // Cancel: first a short confirmation, then the request.
  const [confirmCancel, setConfirmCancel] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [cancelError, setCancelError] = useState<string | null>(null)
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
    setConfirmCancel(false)
    setCancelError(null)
  }), [])

  // A removed player's finished job goes too (its Try again, and the query
  // of its record for the source names, would ask for a player that is gone).
  useEffect(() => onPlayerRemoved((playerId) => {
    setFinished((f) => (f?.playerId === playerId ? null : f))
  }), [])

  const query = useQuery({
    // jobId in the key: a new job must not reuse the previous job's cached
    // final status (that would end the new one immediately).
    queryKey: ['importStatus', stored?.playerId, stored?.jobId],
    queryFn: async () => {
      const { playerId, jobId, full = false, reanalysis } = stored!
      const s = await getImportStatus(playerId)
      // A newer job was stored while this request was in flight (e.g. the
      // on-open import replacing a leftover entry): leave it alone.
      if (getStoredImport()?.jobId !== jobId) return s
      // When the job ends (done, failed or cancelled), keep a copy for
      // display and clear the stored import right away, so the auto-import
      // and Force import are never blocked by a finished job. A failure or a
      // warning pops the toast open even if it was minimized.
      if (s && isFinalJobStatus(s.status)) {
        setFinished(isQuietAutoImport(stored!, s) ? null : { playerId, full, reanalysis, status: s })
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
    refetchInterval: (q) => (isFinalJobStatus(q.state.data?.status) ? false : 1000),
  })

  // The one ongoing health poll of the app: every 10 s, every second while
  // an engine retry is downloading/starting Stockfish or an update to a
  // newer Stockfish is being installed.
  const healthQuery = useQuery({
    queryKey: ['health'],
    queryFn: getHealth,
    refetchInterval: (q) => {
      const e = q.state.data?.engine_state
      return e === 'downloading' || e === 'starting' || q.state.data?.engine_updating ? 1000 : 10000
    },
  })
  // A dismissed engine notice stays hidden until its text changes.
  const [dismissedNotice, setDismissedNotice] = useState<string | null>(null)
  // A missing engine can be folded to its one status line (it would
  // otherwise cover the bottom of a narrow window for good); it unfolds
  // again when the error changes.
  const [foldedEngineError, setFoldedEngineError] = useState<string | null>(null)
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

  // The source(s) of the job's player (not necessarily the active one), named
  // in the texts below once known: "chess.com", or "chess.com and Lichess".
  const jobProviders = usePlayerProviders(stored?.playerId ?? finished?.playerId)
  const source = jobProviders ? providersName(jobProviders) : null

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
  const isActive = stored && status && !isFinalJobStatus(status.status)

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

  // A clean "done" and a cancel disappear by themselves; failures and
  // warnings stay until dismissed.
  useEffect(() => {
    const st = finished?.status
    if (st && ((st.status === 'done' && !st.error) || st.status === 'cancelled')) {
      const t = setTimeout(() => setFinished(null), 8000)
      return () => clearTimeout(t)
    }
  }, [finished])

  const retry = () => {
    if (!finished) return
    const { playerId, full, reanalysis } = finished
    setRetrying(true)
    setRetryError(null)
    const start = reanalysis ? startReanalysis(playerId, reanalysis) : startImport(playerId, { full })
    start
      .then(({ job_id }) => setStoredImport({ playerId, jobId: job_id, full, reanalysis }))
      .catch((e: unknown) => setRetryError(e instanceof Error ? e.message : 'Could not start it again'))
      .finally(() => setRetrying(false))
  }

  const cancelNow = () => {
    if (!stored) return
    const { playerId } = stored
    setCancelling(true)
    setCancelError(null)
    // Nothing may start again by itself in this session: the on-open import
    // waits for a running job to end and would then start a new one.
    suppressAutoImport()
    cancelImport(playerId)
      .then(() => queryClient.invalidateQueries({ queryKey: ['importStatus', playerId] }))
      .catch((e: unknown) => setCancelError(e instanceof Error ? e.message : 'Could not cancel'))
      .finally(() => {
        setCancelling(false)
        setConfirmCancel(false)
      })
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
  const engineUpdating = !!health?.engine_updating
  const engineBusy = health?.engine_state === 'downloading' || health?.engine_state === 'starting'
    || engineUpdating
  // A failed update to a newer Stockfish: the current engine keeps working.
  const engineNotice = health?.engine_notice && health.engine_notice !== dismissedNotice
    ? health.engine_notice
    : null
  const engineMissing = !!health && !engineOk && !engineBusy
  const engineErrorKey = engineMissing ? (health.engine_error || 'unavailable') : null
  const engineLabel = engineUpdating
    ? 'Updating Stockfish…'
    : engineOk
    ? health!.engine
    : health?.engine_state === 'downloading'
      ? 'Downloading Stockfish…'
      : health?.engine_state === 'starting'
        ? 'Starting Stockfish…'
        : 'Engine unavailable'

  const result = !stored ? finished?.status : undefined
  // A job that analyzes stored games (re-analysis, or games still without
  // analysis after a restart): nothing is downloaded.
  const jobKind = (stored ? status : result)?.kind
  const isReanalysis = jobKind === 'reanalysis'
  const noDownload = isReanalysis || jobKind === 'recovery'
  // The download waits because its source asked the app to slow down (a
  // Lichess rate limit, about a minute). Said with the fixed time it goes on,
  // never as a countdown, so the live region below speaks it once.
  const waitingAt = isActive && !noDownload && status?.waiting_until
    ? formatTime(status.waiting_until) : ''
  const waitingNote = waitingAt
    ? `${status?.waiting_source ?? 'The site'} asked the app to slow down. Downloading again at ${waitingAt}.`
    : ''
  // A finish whose note only informs (a Lichess account without games the
  // analysis can use): no warning, but the note stays until dismissed.
  const infoOnly = result?.status === 'done' && !!result.error && !!result.note_is_info

  // Read out by screen readers when it changes: job started / finished /
  // failed / cancelled, engine problems. Never the counters, which change
  // every second. Always rendered, also while the toast is hidden.
  const announcement = result?.status === 'failed'
    ? `${isReanalysis ? 'Re-analysis' : 'Import'} failed. ${result.error ?? ''}`
    : result?.status === 'cancelled'
      ? (isReanalysis ? 'Re-analysis cancelled.' : 'Analysis cancelled.')
      : infoOnly
        ? `Import finished. ${result!.error}`
      : result?.status === 'done' && result.error
        ? `${isReanalysis ? 'Re-analysis' : 'Import'} finished, with a problem. ${result.error}`
      : result?.status === 'done'
        ? (isReanalysis
          ? 'Re-analysis complete.'
          : result.total_games === 0 ? 'Up to date: no new games.' : 'Analysis complete.')
        : stored
          ? (isReanalysis
            ? 'Re-analyzing games.'
            : `Importing and analyzing games.${waitingNote ? ` ${waitingNote}` : ''}`)
          : engineUpdating
            ? 'Updating Stockfish.'
            : health && !engineOk && !engineBusy
              ? `Engine unavailable. ${health.engine_error ?? ''}`
              : engineNotice
                ? `Stockfish was not updated. ${engineNotice}`
                : ''
  const live = (
    <p className="sr-only" role="status" aria-live="polite">{announcement}</p>
  )

  // Nothing to show. An engine that works hides the panel, unless an update
  // is being installed or one failed (the notice stays until dismissed).
  if (!stored && !finished && engineOk && !engineNotice && !engineUpdating) return live
  if (!stored && !finished && !health) return live

  // Minimized — don't render (navbar icon handles reopening)
  if (!visible && (stored || finished)) return live

  // Only the missing engine to report (no job, no result): it can be folded
  // to its status line, which stays in view.
  const foldable = !stored && !finished && engineMissing
  const folded = foldable && foldedEngineError === engineErrorKey

  return (
    <>
    {live}
    <section
      aria-label="Import and analysis progress"
      // overflow-wrap is inherited: a long path or word in any message
      // (an engine error names the full path) breaks inside the card.
      // Narrow window: a full-width card in App's bottom column (with the
      // update notice). From sm on: top right, under the navigation bar,
      // never so tall that it reaches the update notice at the bottom right.
      className="w-full sm:fixed sm:top-16 sm:right-[var(--page-gutter)] sm:w-80 sm:z-50
                 sm:max-h-[calc(100dvh-13rem)] sm:overflow-y-auto
                 bg-card border border-gray-700 rounded-lg shadow-xl p-3 space-y-2 [overflow-wrap:anywhere]"
    >
      {/* Engine status */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 text-xs">
          <span className={`w-2 h-2 rounded-full ${
            engineUpdating ? 'bg-amber-400 animate-pulse'
              : engineOk ? 'bg-green-500' : engineBusy ? 'bg-amber-400 animate-pulse' : 'bg-red-500'}`} />
          <span className="text-gray-400">{engineLabel}</span>
        </div>
        {stored && (
          <button type="button" onClick={() => setToastVisible(false)}
            className="text-gray-500 hover:text-white text-xs" title="Minimize"
            aria-label="Minimize the progress panel">✕</button>
        )}
        {result && (
          <button type="button" onClick={() => setFinished(null)}
            className="text-gray-500 hover:text-white text-xs" title="Dismiss"
            aria-label="Dismiss">✕</button>
        )}
        {!stored && !result && engineNotice && (
          <button type="button" onClick={() => setDismissedNotice(engineNotice)}
            className="text-gray-500 hover:text-white text-xs" title="Dismiss"
            aria-label="Dismiss the Stockfish notice">✕</button>
        )}
        {foldable && (
          <button type="button" aria-expanded={!folded} aria-label="Details of the engine problem"
            onClick={() => setFoldedEngineError(folded ? null : engineErrorKey)}
            className="text-gray-500 hover:text-white text-xs"
            title={folded ? 'Show details' : 'Hide details'}>
            {folded ? 'Details' : 'Hide'}
          </button>
        )}
      </div>

      {/* An update to a newer Stockfish: being installed, or it failed while
          the current engine keeps working (try again without restarting). */}
      {engineUpdating && (
        <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>
          A newer Stockfish is downloaded once and tested. If that fails, the current engine keeps working.
        </p>
      )}
      {engineOk && !engineUpdating && engineNotice && (
        <div>
          <p className="text-xs" style={{ color: 'var(--warning)' }}>⚠ {engineNotice}</p>
          <button type="button" onClick={retryEngineNow}
            className="mt-1.5 px-2 py-1 border border-gray-600 rounded text-xs text-gray-300
                       hover:border-indigo-500 hover:text-white transition-colors">
            ↻ Try again
          </button>
          {engineRetryError && (
            <p className="text-[10px] mt-1" style={{ color: 'var(--text-danger)' }}>{engineRetryError}</p>
          )}
        </div>
      )}

      {/* Engine missing: why, and a way to try again without restarting */}
      {engineMissing && !folded && (
        <div>
          <p className="text-red-400 text-xs">
            {health.engine_error || 'The Stockfish engine is not running.'}
          </p>
          <p className="text-gray-500 text-[11px] mt-0.5">
            Games can still be imported; they are analyzed once the engine works.
          </p>
          <button type="button" onClick={retryEngineNow}
            className="mt-1.5 px-2 py-1 border border-gray-600 rounded text-xs text-gray-300
                       hover:border-indigo-500 hover:text-white transition-colors">
            ↻ Try again
          </button>
          {engineRetryError && (
            <p className="text-[10px] mt-1" style={{ color: 'var(--text-danger)' }}>{engineRetryError}</p>
          )}
        </div>
      )}

      {/* Pending */}
      {stored && !status && (
        <div className="text-white text-sm font-medium flex items-center gap-1.5">
          ♟ {source ? `Connecting to ${source}...` : 'Connecting...'}
        </div>
      )}

      {/* Active job */}
      {isActive && (
        <>
          {/* Step 1: Download games from the player's source (not for a job
              that only analyzes stored games) */}
          {noDownload ? (
            <p className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>
              {isReanalysis
                ? `Re-analyzing ${status!.total_games.toLocaleString()} game${status!.total_games === 1 ? '' : 's'} with the current settings`
                : `Analyzing ${status!.total_games.toLocaleString()} game${status!.total_games === 1 ? '' : 's'} left from last time`}
            </p>
          ) : (
            <>
              <StepBlock
                icon="♟"
                title="Download games"
                subtitle={source ? `Fetching from ${source}` : 'Fetching games'}
                current={status!.imported_games}
                total={status!.total_games}
                // Waiting for the source is still the download, not its end.
                active={!!importing || !!waitingNote}
                done={!importing && !waitingNote}
              />
              {waitingNote && (
                <p className="text-[11px] pl-5" style={{ color: 'var(--text-secondary)' }}>
                  {waitingNote}
                </p>
              )}
            </>
          )}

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
                <span style={{ color: 'var(--success)' }} title="Already in local database">
                  ⚡ {status!.cache_hits.toLocaleString()} cached
                </span>
              )}
              {status!.cloud_hits > 0 && (
                <span style={{ color: 'var(--source-cloud)' }} title="Lichess cloud eval">
                  ☁ {status!.cloud_hits.toLocaleString()} cloud
                </span>
              )}
              {status!.tablebase_hits > 0 && (
                <span style={{ color: 'var(--source-tablebase)' }} title="Perfect endgame eval (≤7 pieces)">
                  ♚ {status!.tablebase_hits.toLocaleString()} tablebase
                </span>
              )}
              {status!.engine_hits > 0 && (
                <span style={{ color: 'var(--source-engine)' }} title="Computed by local Stockfish">
                  ♜ {status!.engine_hits.toLocaleString()} Stockfish
                </span>
              )}
            </div>
          )}

          {/* Progress bar + ETA */}
          <div>
            <div
              className="w-full bg-gray-700 rounded-full h-1.5"
              role="progressbar"
              aria-label="Overall progress"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={progress}
            >
              <div className="bg-indigo-500 h-1.5 rounded-full transition-all"
                style={{ width: `${progress}%` }} />
            </div>
            <div className="flex justify-between mt-1">
              <span className="text-[10px] text-gray-500">{progress}%</span>
              {etaStr && <span className="text-[10px] text-gray-500">{etaStr}</span>}
            </div>
          </div>

          {/* Cancel, with a short confirmation first */}
          {confirmCancel ? (
            <div className="rounded border p-2 text-xs" style={{ borderColor: 'var(--border)' }}>
              <p style={{ color: 'var(--text-secondary)' }}>
                {isReanalysis
                  ? 'Stop the re-analysis? Games that are finished keep their new analysis; the others keep their previous one.'
                  : 'Stop the import and analysis? Games that are finished stay analyzed; the rest is analyzed the next time Chess Review starts.'}
              </p>
              <div className="mt-1.5 flex gap-2">
                <button type="button" onClick={cancelNow} disabled={cancelling}
                  className="px-2 py-1 border rounded disabled:opacity-40 transition-colors"
                  style={{ borderColor: 'var(--danger)', color: 'var(--text-danger)' }}>
                  {cancelling ? 'Stopping…' : 'Stop'}
                </button>
                <button type="button" onClick={() => setConfirmCancel(false)} disabled={cancelling}
                  className="px-2 py-1 border border-gray-600 rounded text-gray-300
                             hover:border-indigo-500 hover:text-white disabled:opacity-40 transition-colors">
                  Keep going
                </button>
              </div>
            </div>
          ) : (
            <div className="flex justify-end">
              <button type="button" onClick={() => setConfirmCancel(true)}
                className="text-[11px] text-gray-500 hover:text-white underline-offset-2 hover:underline">
                Cancel
              </button>
            </div>
          )}
          {cancelError && (
            <p className="text-[10px]" style={{ color: 'var(--text-danger)' }}>{cancelError}</p>
          )}
        </>
      )}

      {result?.status === 'failed' && (
        <div>
          <p className="text-red-400 text-xs">✕ {result.error || (isReanalysis ? 'Re-analysis failed.' : 'Import failed.')}</p>
          <button onClick={retry} disabled={retrying}
            className="mt-1.5 px-2 py-1 border border-gray-600 rounded text-xs text-gray-300
                       hover:border-indigo-500 hover:text-white disabled:opacity-40 transition-colors">
            ↻ Try again
          </button>
          {retryError && (
            <p className="text-[10px] mt-1" style={{ color: 'var(--text-danger)' }}>{retryError}</p>
          )}
        </div>
      )}

      {result?.status === 'cancelled' && (
        <div className="rounded p-2 border" style={{ borderColor: 'var(--border)' }}>
          <div className="text-sm font-medium" style={{ color: 'var(--text-primary)' }}>
            <span aria-hidden>■</span> Cancelled
          </div>
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-secondary)' }}>
            {result.analyzed_games > 0
              ? `${result.analyzed_games} game${result.analyzed_games === 1 ? '' : 's'} ${isReanalysis ? 're-analyzed' : 'analyzed'} before stopping. `
              : ''}
            {isReanalysis
              ? 'The other games keep their previous analysis; start the re-analysis again on the Settings page to continue.'
              : 'The games that are left are analyzed the next time you start Chess Review.'}
          </p>
        </div>
      )}

      {/* Finished, with a note that only informs (a Lichess account without
          games the analysis can use): no warning colour and nothing to try
          again, but it stays until dismissed so it can be read. */}
      {infoOnly && (
        <div className="border rounded p-2" style={{ borderColor: 'var(--border)' }}>
          <div className="flex items-center gap-1.5 text-sm font-medium" style={{ color: 'var(--text-primary)' }}>
            <Info className="size-4 shrink-0" aria-hidden /> Finished
          </div>
          <p className="text-xs mt-0.5" style={{ color: 'var(--text-secondary)' }}>
            {result!.total_games === 0
              ? 'No new games were downloaded.'
              : `${result!.imported_games} games · ${result!.analyzed_positions.toLocaleString()} positions`}
          </p>
          <p className="text-xs mt-1.5" style={{ color: 'var(--text-secondary)' }}>{result!.error}</p>
        </div>
      )}

      {/* Finished, but with a note (an account whose source failed while the
          others were imported, months that could not be downloaded, games
          that could not be read): neither a clean success nor a failure. */}
      {result?.status === 'done' && result.error && !infoOnly && (
        <div
          className="border rounded p-2"
          style={{ background: tint('var(--warning)', 10), borderColor: tint('var(--warning)', 30), color: 'var(--warning)' }}
        >
          <div className="flex items-center gap-1.5 text-sm font-medium">
            <span aria-hidden>⚠</span> Finished, with a problem
          </div>
          <p className="text-xs mt-0.5">
            {result.total_games === 0
              ? (isReanalysis ? 'Nothing was re-analyzed.' : 'No new games were downloaded.')
              : `${result.imported_games} games · ${result.analyzed_positions.toLocaleString()} positions`}
          </p>
          <p className="text-xs mt-1.5">{result.error}</p>
          {!isReanalysis && (
            <button onClick={retry} disabled={retrying}
              className="mt-1.5 px-2 py-1 border border-gray-600 rounded text-xs text-gray-300
                         hover:border-indigo-500 hover:text-white disabled:opacity-40 transition-colors">
              ↻ Try again
            </button>
          )}
          {retryError && (
            <p className="text-[10px] mt-1" style={{ color: 'var(--text-danger)' }}>{retryError}</p>
          )}
        </div>
      )}

      {result?.status === 'done' && !result.error && (
        <div
          className="border rounded p-2"
          style={{ background: tint('var(--success)', 10), borderColor: tint('var(--success)', 30), color: 'var(--success)' }}
        >
          {result.total_games === 0 && isReanalysis ? (
            <div className="flex items-center gap-1.5 text-sm font-medium">
              <span aria-hidden>✓</span> Nothing to re-analyze
            </div>
          ) : result.total_games === 0 ? (
            <>
              <div className="flex items-center gap-1.5 text-sm font-medium">
                <span aria-hidden>✓</span> Up to date
              </div>
              <p className="text-xs mt-0.5">{source ? `No new games on ${source}` : 'No new games'}</p>
            </>
          ) : (
            <>
              <div className="flex items-center gap-1.5 text-sm font-medium">
                <span aria-hidden>✓</span> {isReanalysis ? 'Re-analysis complete' : 'Analysis complete'}
              </div>
              <p className="text-xs mt-0.5">
                {result.imported_games} games · {result.analyzed_positions.toLocaleString()} positions
              </p>
              <div className="flex flex-wrap gap-x-3 text-[10px] mt-1">
                {result.cache_hits > 0 && <span>⚡ {result.cache_hits.toLocaleString()} cached</span>}
                {result.cloud_hits > 0 && <span>☁ {result.cloud_hits.toLocaleString()} cloud</span>}
                {result.tablebase_hits > 0 && <span>♚ {result.tablebase_hits.toLocaleString()} tablebase</span>}
                <span>♜ {result.engine_hits.toLocaleString()} Stockfish</span>
              </div>
            </>
          )}
        </div>
      )}
    </section>
    </>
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
  // Theme colours, no opacity on top: every state keeps 4.5:1.
  const stateColor = done ? 'var(--success)' : active ? 'var(--text-primary)' : 'var(--text-muted)'
  const subColor = done ? 'var(--success)' : active ? 'var(--text-secondary)' : 'var(--text-muted)'

  return (
    <div className="flex gap-2">
      <span className="text-sm mt-0.5" style={{ color: stateColor }} aria-hidden>
        {done ? '✓' : icon}
      </span>
      <div className="flex-1 min-w-0">
        <div className="flex items-center justify-between">
          <span className="text-sm font-medium" style={{ color: stateColor }}>{title}</span>
          {total > 0 && (
            <span className={`text-xs font-mono ${active ? 'text-indigo-400' : 'text-gray-500'}`}>
              {current.toLocaleString()} / {total.toLocaleString()}
            </span>
          )}
        </div>
        <p className="text-[11px]" style={{ color: subColor }}>{subtitle}</p>
      </div>
    </div>
  )
}
