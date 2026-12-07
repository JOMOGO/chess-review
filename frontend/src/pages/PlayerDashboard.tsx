import { useEffect, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import type { LucideIcon } from 'lucide-react'
import { PLACE_ICON } from '../lib/icons'
import {
  listGames, startImport, isApiError,
  getAccuracyTrend, saveBookmarkedPgn, getPracticeDaily, startPracticeDaily,
} from '../api/client'
import { practiceHref } from '../lib/gameLinks'
import {
  setStoredPlayer, setStoredImport, getStoredImport, getStoredPlayer, clearStoredPlayer, storedPlayerOf,
} from '../lib/storage'
import { useAnalysisCoverage, useLastImport, usePlayer } from '../lib/usePlayerData'
import QueryError from '../components/QueryError'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import GameRow, { GameRowSkeleton } from '../components/GameRow'
import {
  LoadingRegion, Skeleton, SkeletonCard, SkeletonText, StatCardSkeleton,
} from '../components/Skeleton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import StreakBlock from '../components/StreakBlock'
import { CPL_EXPLANATION } from '../lib/explanations'
import { playerProviders, providerName, providersName } from '../lib/provider'

export default function PlayerDashboard() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  const navigate = useNavigate()

  // Counts and lists refresh while a job runs and when it ends: the
  // ImportToast (the one poller of the job) invalidates them, throttled.
  // useAnalysisCoverage re-renders when the stored import changes, so the
  // download button of an empty dashboard becomes clickable again the
  // moment the toast clears it.
  const coverage = useAnalysisCoverage(id)
  const importRunning = coverage.importRunning
  // Keep the download button disabled while any job is being followed.
  const anyImportRunning = !!getStoredImport()

  const playerQuery = usePlayer(id)
  const player = playerQuery.data
  const playerGone = isApiError(playerQuery.error, 404)

  useEffect(() => {
    if (player) {
      setStoredPlayer(storedPlayerOf(player))
    }
  }, [player])

  // The stored player no longer exists: forget it and show the import page
  // instead of sending the user here on every start.
  useEffect(() => {
    const saved = getStoredPlayer()
    if (!playerGone || !saved || saved.id !== id) return
    clearStoredPlayer()
    navigate('/', {
      replace: true,
      state: { playerGone: true, username: saved.username, provider: saved.provider },
    })
  }, [playerGone, id, navigate])

  const gamesQuery = useQuery({
    queryKey: ['games', id, { limit: 5 }],
    queryFn: () => listGames(id!, { limit: 5 }),
    enabled: !!id,
  })

  // Your bookmarked games (the star on the review page): a short list, only
  // shown when there are any. Not range-filtered: a bookmark is a bookmark.
  const bookmarkedQuery = useQuery({
    queryKey: ['games', id, { bookmarked: true, limit: 5 }],
    queryFn: () => listGames(id!, { bookmarked: true, limit: 5 }),
    enabled: !!id,
  })
  const saveBookmarked = useMutation({ mutationFn: () => saveBookmarkedPgn(id!) })

  const trendQuery = useQuery({
    queryKey: ['accuracyTrend', id, range, timeClass],
    queryFn: () => getAccuracyTrend(id!, timeClass, range),
    enabled: !!id,
  })

  // A player without games gets a button to download them here: a full
  // import, which walks every archive month at the player's source and
  // pulls in any game that isn't already in the local DB (existing games
  // are left alone, see taskqueue/tasks.py::_import_games). Otherwise the
  // check on open fetches new games; Force import is on the Settings page.
  const forceImportMutation = useMutation({
    mutationFn: async () => {
      const { job_id } = await startImport(id!, { full: true })
      setStoredImport({ playerId: id!, jobId: job_id, full: true })
    },
  })

  const games = gamesQuery.data
  const trend = trendQuery.data ?? []

  // Only needed to explain an empty dashboard (did the last import fail?).
  const noGames = player?.total_games_imported === 0
  const lastImportQuery = useLastImport(id, noGames && !importRunning)

  const filters = (
    <div className="filter-row mb-4">
      <RangeTempoFilters
        range={range}
        onRangeChange={setRange}
        timeClass={timeClass}
        onTimeClassChange={setTimeClass}
      />
    </div>
  )

  // While the player loads: the same root <div> with the filters as its
  // second child, as in the page below, so they stay the same elements when
  // the player comes (a focused filter keeps the focus).
  if (playerQuery.isLoading) {
    return (
      <div>
        <SkeletonText className="text-3xl font-bold w-64 mb-6" />
        {filters}
        <DashboardSkeleton />
      </div>
    )
  }

  if (playerGone) {
    return (
      <div className="py-10 text-center">
        <p className="text-lg mb-2" style={{ color: 'var(--text-primary)' }}>Player not found</p>
        <p className="text-sm mb-4" style={{ color: 'var(--text-secondary)' }}>
          There is no player with this address in the local database.
        </p>
        <Link to="/import" className="text-sm text-indigo-400 hover:text-indigo-300">
          Import a player
        </Link>
      </div>
    )
  }
  if (playerQuery.isError || !player) {
    return (
      <QueryError
        message="Could not load this player."
        error={playerQuery.error}
        onRetry={() => playerQuery.refetch()}
      />
    )
  }

  // The player's total; the toast refreshes the player query while an
  // import runs. (A job's own counters only cover the games that job
  // handles, which after the first import is usually just a few.)
  const totalGames = player.total_games_imported
  const analyzedGames = coverage.analyzedGames
  const lastImport = lastImportQuery.data
  // "chess.com", or "chess.com and Lichess" for a player with both accounts.
  const providers = playerProviders(player)
  const source = providersName(providers)
  // An account whose name differs from the player's is named in the header.
  const otherNames = player.accounts.filter(
    (a) => a.username.toLowerCase() !== player.username.toLowerCase(),
  )

  // One or two sentences on why the cards are empty, and what to do. Without
  // games (and no import running) the note gets a button that downloads them.
  let emptyNote: ReactNode = null
  const offerDownload = totalGames === 0 && !importRunning
  if (totalGames === 0) {
    if (importRunning) {
      emptyNote = `Importing your games from ${source}. The numbers below fill in as games are downloaded and analyzed; the panel at the top right shows the progress.`
    } else if (lastImport?.status === 'failed') {
      emptyNote = (
        <>
          The last import failed: {lastImport.error || 'unknown error.'} Download your games
          again with the button below, or{' '}
          <Link to="/import" className="text-indigo-400 hover:text-indigo-300">switch player</Link>{' '}
          if the username or the source is wrong.
        </>
      )
    } else if (lastImport?.status === 'cancelled') {
      emptyNote = 'The last import was cancelled before any games were downloaded. Start it again with the button below.'
    } else if (lastImport?.status === 'done' && lastImport.error) {
      // Finished, but with a warning (e.g. months that could not be downloaded).
      emptyNote = <>The last import found no games: {lastImport.error} Try again with the button below.</>
    } else if (lastImport?.status === 'done') {
      emptyNote = providers.length > 1
        ? `${source} have no finished games for these accounts yet. Once you have played some, fetch them with the button below.`
        : `${source} has no finished games for this account yet. Once you have played some, fetch them with the button below.`
    } else {
      emptyNote = `No games imported yet. Download your games from ${source} with the button below.`
    }
  } else if (analyzedGames === 0) {
    emptyNote = importRunning
      ? `Your ${totalGames} games are being analyzed. The numbers below fill in as each game finishes.`
      : `None of your ${totalGames} games has been analyzed yet. Analysis runs by itself while Stockfish is available; the status panel at the top right says if it isn't.`
  } else if (analyzedGames !== undefined && trendQuery.isSuccess && trend.length === 0) {
    emptyNote = 'No analyzed games in this range or tempo. Pick a wider range or another tempo.'
  }

  const avgAccuracy = trend.length > 0
    ? Math.round((trend.reduce((s, d) => s + d.accuracy, 0) / trend.length) * 10) / 10
    : null
  const avgCpl = trend.length > 0
    ? Math.round((trend.reduce((s, d) => s + d.avg_cpl, 0) / trend.length) * 10) / 10
    : null
  const wins = trend.filter((d) => d.user_result === 'win').length
  const draws = trend.filter((d) => d.user_result === 'draw').length
  const losses = trend.filter((d) => d.user_result === 'loss').length
  const scoreRate = trend.length > 0
    ? Math.round(((wins + 0.5 * draws) / trend.length) * 1000) / 10
    : null

  return (
    <div>
      <div className="flex items-center justify-between mb-6 flex-wrap gap-2">
        <div className="flex items-baseline gap-3 flex-wrap">
          <h1 className="text-3xl font-bold" style={{ color: 'var(--text-primary)' }}>
            {player.username}
          </h1>
          <span className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            <span className="sr-only">Games from </span>{source}
            {otherNames.map((a) => (
              <span key={a.id}> · {a.username} on {providerName(a.provider)}</span>
            ))}
          </span>
        </div>
      </div>

      {filters}

      {trendQuery.isError ? (
        <QueryError
          compact
          message="Could not load your accuracy figures."
          error={trendQuery.error}
          onRetry={() => trendQuery.refetch()}
        />
      ) : emptyNote && (
        <div
          className="rounded-lg border p-4 mb-4 text-sm"
          style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-secondary)' }}
        >
          {emptyNote}
          {offerDownload && (
            <div className="mt-3 flex items-center gap-3 flex-wrap">
              <button
                type="button"
                onClick={() => forceImportMutation.mutate()}
                disabled={forceImportMutation.isPending || anyImportRunning}
                className="btn-primary"
              >
                {forceImportMutation.isPending ? 'Starting…' : `↓ Download games from ${source}`}
              </button>
              {forceImportMutation.isError && (
                <p role="alert" className="text-sm" style={{ color: 'var(--text-danger)' }}>
                  Could not start the import: {forceImportMutation.error.message}
                </p>
              )}
            </div>
          )}
        </div>
      )}

      <div className={SUMMARY_GRID}>
        <SummaryCard
          label="Avg accuracy"
          value={avgAccuracy != null ? `${avgAccuracy}%` : '—'}
          info={
            <>
              Mean per-game accuracy across the selected range. Each game is
              0-100 based on how much win probability you gave up per move.
            </>
          }
        />
        <SummaryCard
          label="Avg CPL"
          value={avgCpl != null ? avgCpl.toFixed(1) : '—'}
          info={CPL_EXPLANATION}
        />
        <SummaryCard
          label="Score"
          value={scoreRate != null ? `${scoreRate}%` : '—'}
          sub={trend.length > 0 ? `${wins}W ${draws}D ${losses}L` : undefined}
          info={
            <>
              Tournament score: wins count 1, draws 0.5, losses 0. Includes
              every analyzed game in the range.
            </>
          }
        />
        <SummaryCard
          label="Analyzed games"
          value={
            // The total is over every tempo; next to a single-tempo count it
            // would read as "most games are not analysed".
            timeClass === 'all' && totalGames > 0 && totalGames !== trend.length
              ? `${trend.length} / ${totalGames}`
              : trend.length
          }
          sub={timeClass === 'all' ? undefined : `${timeClass} only`}
          info={
            <>
              The first number is how many games had enough user moves to
              score accuracy. The second is the total finished engine
              analysis in the selected range. They differ when you have
              extremely short games (instant resignations, 0-ply abandons)
              — those still get analyzed but there&apos;s nothing to score.
            </>
          }
        />
      </div>

      <Link
        to={`/players/${id}/recommendations`}
        className="block rounded-lg p-4 border mb-3 transition-colors hover:border-indigo-500"
        style={{
          background:
            'linear-gradient(135deg, color-mix(in srgb, var(--bg-card) 92%, #6366f1) 0%, var(--bg-card) 100%)',
          borderColor: 'var(--border)',
        }}
      >
        <div className="flex items-center gap-3">
          <PLACE_ICON.recommendations className="w-6 h-6 text-indigo-400" strokeWidth={1.75} aria-hidden />
          <div>
            <p className="font-semibold" style={{ color: 'var(--text-primary)' }}>
              What should you train?
            </p>
            <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
              Ranked weaknesses with concrete next steps.
            </p>
          </div>
        </div>
      </Link>

      <PracticeCard playerId={id!} />

      <div className={NAV_GRID}>
        <NavCard to={`/players/${id}/games`} Icon={PLACE_ICON.games} label="Games" desc={`${totalGames} games`} />
        <NavCard to={`/players/${id}/accuracy`} Icon={PLACE_ICON.accuracy} label="Accuracy" desc="Trend over time" />
        <NavCard to={`/players/${id}/openings`} Icon={PLACE_ICON.openings} label="Openings" desc="Win rates & move tree" />
        <NavCard to={`/players/${id}/phases`} Icon={PLACE_ICON.phases} label="Phases" desc="Opening / Middle / End" />
        <NavCard to={`/players/${id}/time`} Icon={PLACE_ICON.time} label="Time Pressure" desc="CPL vs clock" />
        <NavCard to={`/players/${id}/ratings`} Icon={PLACE_ICON.ratings} label="By Rating" desc="vs opponent strength" />
        <NavCard to={`/players/${id}/tactics`} Icon={PLACE_ICON.tactics} label="Tactics" desc="Forks, pins, missed mates" />
        <NavCard to={`/players/${id}/endgames`} Icon={PLACE_ICON.endgames} label="Endgames" desc="Conversion of won endgames" />
        <NavCard to={`/players/${id}/endings`} Icon={PLACE_ICON.endings} label="Game Endings" desc="On time, resigned, drawn" />
      </div>

      {bookmarkedQuery.isError ? (
        <div className="mb-8">
          <QueryError
            compact
            message="Could not load your bookmarked games."
            error={bookmarkedQuery.error}
            onRetry={() => bookmarkedQuery.refetch()}
          />
        </div>
      ) : bookmarkedQuery.data && bookmarkedQuery.data.total > 0 && (
        <section className="mb-8" aria-labelledby="bookmarked-heading">
          <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
            <h2 id="bookmarked-heading" className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>
              <span aria-hidden style={{ color: 'var(--warning)' }}>★</span> Bookmarked games
            </h2>
            <div className="flex items-center gap-3 flex-wrap">
              <button
                type="button"
                onClick={() => saveBookmarked.mutate()}
                disabled={saveBookmarked.isPending}
                title="Save every bookmarked game, annotated, as one PGN file in your Downloads folder"
                className="px-3 py-1 text-xs rounded border hover:border-indigo-500 disabled:opacity-50"
                style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', color: 'var(--text-secondary)' }}
              >
                {saveBookmarked.isPending ? 'Saving…' : 'Save all as PGN'}
              </button>
              <Link to={`/players/${id}/games?bookmarked=yes`} className="text-sm text-indigo-400 hover:text-indigo-300">
                View all ({bookmarkedQuery.data.total}) →
              </Link>
            </div>
          </div>
          <div role="status" aria-live="polite">
            {saveBookmarked.isSuccess && (
              <p className="text-xs mb-2 break-all" style={{ color: 'var(--success)' }}>
                Saved {saveBookmarked.data.games} game{saveBookmarked.data.games === 1 ? '' : 's'} to {saveBookmarked.data.path}
              </p>
            )}
            {saveBookmarked.isError && (
              <p className="text-xs mb-2" style={{ color: 'var(--text-danger)' }}>
                Could not save the file: {saveBookmarked.error.message}
              </p>
            )}
          </div>
          <div className="space-y-1.5">
            {bookmarkedQuery.data.games.map((g) => (
              <GameRow
                key={g.id}
                to={`/games/${g.id}`}
                from={`/players/${id}`}
                userColor={g.user_color}
                result={g.user_result}
                playedAt={g.played_at}
                players={`${g.white_username} vs ${g.black_username}`}
                badge={g.has_notes && (
                  <span className="text-xs leading-none" style={{ color: 'var(--text-muted)' }}
                    role="img" aria-label="Has a note" title="Has a note">✎</span>
                )}
                meta={<span>{g.opening_name || g.eco || '?'} <span className="whitespace-nowrap">&middot; {g.time_class}</span></span>}
              />
            ))}
          </div>
        </section>
      )}

      <div>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>
            Recent Games
          </h2>
          {games && games.games.length > 0 && (
            <Link to={`/players/${id}/games`} className="text-sm text-indigo-400 hover:text-indigo-300">
              View all →
            </Link>
          )}
        </div>
        {gamesQuery.isError ? (
          <QueryError
            compact
            message="Could not load your recent games."
            error={gamesQuery.error}
            onRetry={() => gamesQuery.refetch()}
          />
        ) : gamesQuery.isLoading ? (
          <RecentGamesSkeleton />
        ) : !games || games.games.length === 0 ? (
          <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
            {importRunning ? 'Your games appear here as they are downloaded.' : 'No games yet.'}
          </p>
        ) : (
          <div className="space-y-1.5">
            {games.games.map((g) => (
              <GameRow
                key={g.id}
                to={`/games/${g.id}`}
                from={`/players/${id}`}
                userColor={g.user_color}
                result={g.user_result}
                playedAt={g.played_at}
                players={`${g.white_username} vs ${g.black_username}`}
                meta={<span>{g.opening_name || g.eco || '?'} <span className="whitespace-nowrap">&middot; {g.time_class}</span></span>}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

const SUMMARY_GRID = 'grid grid-cols-2 md:grid-cols-4 gap-3 mb-6'
const NAV_GRID = 'grid grid-cols-2 sm:grid-cols-3 gap-3 mb-8'
const RECENT_GAMES = 5

function RecentGamesSkeleton() {
  return (
    <LoadingRegion label="Loading..." className="space-y-1.5">
      {Array.from({ length: RECENT_GAMES }, (_, i) => <GameRowSkeleton key={i} />)}
    </LoadingRegion>
  )
}

/** The dashboard under its filters while the player loads: the figures, the
 * training and practice cards, the cards to the other pages and the recent
 * games. */
function DashboardSkeleton() {
  return (
      <LoadingRegion label="Loading...">
        <div className={SUMMARY_GRID}>
          {[0, 1, 2, 3].map((i) => (
            // The Score card (the third) has a line under its number; its
            // row takes that height (all four from md, the second row of
            // two below).
            <StatCardSkeleton key={i} label="text-xs leading-6" value="text-2xl font-bold mt-0.5"
              sub={i === 2 ? 'text-xs mt-0.5' : undefined} />
          ))}
        </div>
        {/* What should you train? */}
        <SkeletonCard className="p-4 mb-3 flex items-center gap-3">
          <Skeleton className="size-6 shrink-0" />
          <div className="flex-1 min-w-0">
            <SkeletonText className="w-48" />
            <SkeletonText className="text-sm w-72 max-w-full" />
          </div>
        </SkeletonCard>
        {/* The practice card, in PracticeCard's layout: title, line and
            status, its button and link (wrapping below the text on a narrow
            window), and the compact streak (the week of small day marks)
            under a line. */}
        <SkeletonCard className="p-4 mb-3">
          <div className="flex items-center gap-3 flex-wrap">
            <Skeleton className="size-6 shrink-0" />
            <div className="flex-1 min-w-[14rem]">
              <SkeletonText className="w-52" />
              <SkeletonText className="text-sm w-80 max-w-full" />
              {/* Its line takes two lines on a narrow window. */}
              <SkeletonText className="text-sm w-40 sm:hidden" />
              <SkeletonText className="text-xs w-44 mt-1" />
            </div>
            <div className="flex items-center gap-3 flex-wrap">
              <Skeleton className="h-[34px] w-36 rounded-md" />
              <SkeletonText className="text-sm w-24" />
            </div>
          </div>
          <div className="mt-3 pt-3 border-t text-sm" style={{ borderColor: 'var(--border)' }}>
            <div className="flex items-center gap-x-3 gap-y-1 flex-wrap">
              <SkeletonText className="w-28" />
              <SkeletonText className="w-20" />
              <Skeleton className="h-[31px] w-44" />
            </div>
            <SkeletonText className="text-xs w-56 mt-1" />
          </div>
        </SkeletonCard>
        <div className={NAV_GRID}>
          {Array.from({ length: 9 }, (_, i) => (
            <SkeletonCard key={i} className="min-w-0 p-3 sm:p-4">
              <Skeleton className="size-6 mb-1" />
              <SkeletonText className="w-24" />
              <SkeletonText className="text-sm w-36" />
              {/* Tactics and Endgames: their line wraps in two columns. */}
              {(i === 6 || i === 7) && <SkeletonText className="text-sm w-20 sm:hidden" />}
            </SkeletonCard>
          ))}
        </div>
        <SkeletonText className="text-lg font-semibold w-36 mb-3" />
        <div className="space-y-1.5">
          {Array.from({ length: RECENT_GAMES }, (_, i) => <GameRowSkeleton key={i} />)}
        </div>
      </LoadingRegion>
  )
}

function SummaryCard({
  label,
  value,
  sub,
  info,
}: {
  label: string
  value: string | number
  sub?: string
  info?: React.ReactNode
}) {
  return (
    <div
      className="rounded-lg p-4 border"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <p className="text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
        {label}
        {info && <InfoTip label={`About ${label}`}>{info}</InfoTip>}
      </p>
      <p className="text-2xl font-bold text-indigo-400 mt-0.5">{value}</p>
      {sub && (
        <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>{sub}</p>
      )}
    </div>
  )
}

function NavCard({ to, Icon, label, desc }: { to: string; Icon: LucideIcon; label: string; desc: string }) {
  return (
    <Link
      to={to}
      className="min-w-0 rounded-lg p-3 sm:p-4 border hover:border-indigo-500 transition-colors group"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <Icon className="w-6 h-6 mb-1 text-indigo-400 group-hover:scale-110 transition-transform" strokeWidth={1.75} aria-hidden />
      <p className="font-semibold" style={{ color: 'var(--text-primary)' }}>{label}</p>
      <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>{desc}</p>
    </Link>
  )
}

// Practice: the way in (it is not in the navigation bar). Today's 10 starts
// from here (the set is composed on the click, then the page opens on it);
// free practice is the link next to it.
function PracticeCard({ playerId }: { playerId: string }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const daily = useQuery({
    queryKey: ['practiceDaily', playerId],
    queryFn: () => getPracticeDaily(playerId),
  })
  const start = useMutation({
    mutationFn: () => startPracticeDaily(playerId),
    onSuccess: (data) => {
      queryClient.setQueryData(['practiceDaily', playerId], data)
      navigate(practiceHref(playerId, { mode: 'today' }))
    },
  })
  const d = daily.data
  const todayHref = practiceHref(playerId, { mode: 'today' })
  const n = d?.started ? d.items.length : (d?.available ?? 0)
  const allDone = !!d?.started && d.done >= d.items.length

  let status: ReactNode = null
  let action: ReactNode = null
  // The streak block says where today stands (positions to go, nothing due
  // and when the next comes up); the status line only adds what it doesn't.
  if (d) {
    if (d.started && allDone) {
      status = <>Today&apos;s set is done: {d.first_try} of {n} right at once.</>
      action = <Link to={todayHref} className="btn-secondary">See today&apos;s result</Link>
    } else if (d.started) {
      status = <>{d.done} of {n} done today.</>
      action = <Link to={todayHref} className="btn-primary">Continue today&apos;s {n === 10 ? '10' : n}</Link>
    } else if (n > 0) {
      status = <>{n === 10 ? 'Ten positions' : `${n} position${n === 1 ? '' : 's'}`} ready for today.</>
      action = (
        <button type="button" onClick={() => start.mutate()} disabled={start.isPending}
          className="btn-primary">
          {start.isPending ? 'Picking positions…' : `Start today's ${n === 10 ? '10' : n}`}
        </button>
      )
    }
  }

  return (
    <section
      className="rounded-lg p-4 border mb-3"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      aria-labelledby="practice-card-heading"
    >
      <div className="flex items-center gap-3 flex-wrap">
        <PLACE_ICON.practice className="w-6 h-6 text-indigo-400 shrink-0" strokeWidth={1.75} aria-hidden />
        <div className="flex-1 min-w-[14rem]">
          <h2 id="practice-card-heading" className="font-semibold" style={{ color: 'var(--text-primary)' }}>
            Practice your own mistakes
          </h2>
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            Positions from your games where you went wrong, as puzzles.
          </p>
          {status && <p className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>{status}</p>}
        </div>
        <div className="flex items-center gap-3 flex-wrap">
          {action}
          <Link to={practiceHref(playerId, { mode: 'free' })} className="text-sm text-indigo-400 hover:text-indigo-300">
            Free practice →
          </Link>
        </div>
      </div>
      {/* Not before there is anything to practise. */}
      {d && (d.started || (d.total ?? 0) > 0) && (
        <div className="mt-3 pt-3 border-t" style={{ borderColor: 'var(--border)' }}>
          <StreakBlock daily={d} fetchedAt={daily.dataUpdatedAt} variant="compact" />
        </div>
      )}
      {daily.isError && (
        <div className="-mx-3 -mb-3 mt-2">
          <QueryError compact message="Couldn't load today's practice set." error={daily.error} onRetry={() => daily.refetch()} />
        </div>
      )}
      {start.isError && (
        <div className="-mx-3 -mb-3 mt-2">
          <QueryError compact message="Couldn't start today's set." error={start.error} onRetry={() => start.mutate()} />
        </div>
      )}
    </section>
  )
}
