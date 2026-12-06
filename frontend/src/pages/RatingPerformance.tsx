import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, Legend,
  LineChart, Line, CartesianGrid, LabelList,
} from 'recharts'
import {
  getRatingHistory, getRatingPerformance, listGames,
  type RatingBucket, type RatingPoint, type TimeClassFilter, type TimeRange,
} from '../api/client'
import SegmentedControl from '../components/SegmentedControl'
import {
  formatAxisDate, formatDate, parseTimestamp, timeAxisTicks, timeClassLabel,
} from '../lib/format'
import { providerName } from '../lib/provider'
import { usePlayerProvider } from '../lib/usePlayerData'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import { rangeToPlayedFrom } from '../lib/timeRange'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import InfoTip from '../components/InfoTip'
import GameRow from '../components/GameRow'
import { CPL_EXPLANATION } from '../lib/explanations'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { gameHref, useFromHere } from '../lib/gameLinks'

export default function RatingPerformance() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // The open bucket lives in the URL (?bucket=), so "Back" from a game
  // returns to it.
  const [params, setParams] = useSearchParams()
  const openBucket = params.get('bucket')
  const setOpenBucket = (bucket: string | null) => {
    const next = new URLSearchParams(params)
    if (bucket) next.set('bucket', bucket)
    else next.delete('bucket')
    setParams(next, { replace: true })
  }

  const query = useQuery({
    queryKey: ['ratingPerformance', id, range, timeClass],
    queryFn: () => getRatingPerformance(id!, range, timeClass),
    enabled: !!id,
  })

  const data = query.data ?? []

  if (query.isLoading) return <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />


  const chartData = data.map((d) => ({
    bucket: d.bucket,
    'Win %': Math.round(d.win_rate * 100),
    'Avg CPL': d.avg_cpl,
    Games: d.games,
  }))

  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        ♜ Performance by Rating
      </h1>
      <p className="mb-3" style={{ color: 'var(--text-secondary)' }}>
        How you perform against opponents of different strengths. Click a bucket to drill into those games.
      </p>

      <div className="flex items-center gap-3 mb-5 flex-wrap">
        <RangeTempoFilters
          range={range}
          onRangeChange={setRange}
          timeClass={timeClass}
          onTimeClassChange={setTimeClass}
        />
        <span className="ml-auto text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          What is CPL?
          <InfoTip>{CPL_EXPLANATION}</InfoTip>
        </span>
      </div>

      {data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No analyzed games with a known opponent rating in this range and
          tempo. Pick a wider range or another tempo.
        </AnalysisEmpty>
      ) : (
        <>
          <div
            className="rounded-lg p-4 mb-6 border"
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', height: 350 }}
          >
            <ResponsiveContainer width="100%" height="100%">
              {/* Two measures with their own scale: the win rate (0-100%)
                  on the left axis, the average CPL on the right. A win
                  rate of 0 keeps a sliver of a bar and a "0%" label, so it
                  doesn't read as missing data. */}
              <BarChart data={chartData} margin={{ top: 16, right: 8, left: 8, bottom: 0 }}>
                <XAxis dataKey="bucket" tick={{ fill: 'var(--chart-axis)' }} />
                <YAxis
                  yAxisId="win"
                  domain={[0, 100]}
                  tickFormatter={(v: number) => `${v}%`}
                  tick={{ fill: 'var(--chart-axis)' }}
                  label={{ value: 'Win rate (%)', angle: -90, position: 'insideLeft', fill: 'var(--chart-axis)', fontSize: 12, style: { textAnchor: 'middle' } }}
                />
                <YAxis
                  yAxisId="cpl"
                  orientation="right"
                  tick={{ fill: 'var(--chart-axis)' }}
                  label={{ value: 'Average CPL (centipawns)', angle: 90, position: 'insideRight', fill: 'var(--chart-axis)', fontSize: 12, style: { textAnchor: 'middle' } }}
                />
                <Tooltip
                  contentStyle={{
                    background: 'var(--tooltip-bg)',
                    border: '1px solid var(--tooltip-border)',
                    color: 'var(--text-primary)',
                  }}
                  formatter={(v, name) => [name === 'Win %' ? `${v}%` : String(v), name === 'Win %' ? 'Win rate' : 'Average CPL']}
                />
                <Legend
                  formatter={(value) => (
                    <span style={{ color: 'var(--chart-legend-text)' }}>
                      {value === 'Win %' ? 'Win rate (%, left axis)' : 'Average CPL (right axis)'}
                    </span>
                  )}
                />
                <Bar yAxisId="win" dataKey="Win %" fill="var(--chart-series-2)" minPointSize={3}>
                  <LabelList
                    dataKey="Win %"
                    position="top"
                    formatter={(v) => (Number(v) === 0 ? '0%' : '')}
                    style={{ fill: 'var(--text-secondary)', fontSize: 11 }}
                  />
                </Bar>
                <Bar yAxisId="cpl" dataKey="Avg CPL" fill="var(--chart-series-1)" />
              </BarChart>
            </ResponsiveContainer>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            {data.map((d) => {
              const isOpen = openBucket === d.bucket
              return (
                <div
                  key={d.bucket}
                  className="rounded-lg border overflow-hidden"
                  style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
                >
                  {/* The whole summary toggles the bucket's games. The button
                      is laid over it (not around it) so the InfoTip inside
                      stays a button of its own, not one nested in another. */}
                  <div className="relative p-3">
                    <button
                      type="button"
                      onClick={() => setOpenBucket(isOpen ? null : d.bucket)}
                      aria-expanded={isOpen}
                      aria-label={`Opponents rated ${d.bucket}: ${Math.round(d.win_rate * 100)}% won, ${d.games} games. ${isOpen ? 'Hide' : 'Show'} the games`}
                      className="absolute inset-0 w-full h-full rounded-lg"
                    />
                    <div className="pointer-events-none">
                      <div className="flex items-center justify-between">
                        <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
                          {d.bucket}
                        </p>
                        <span style={{ color: 'var(--text-muted)' }} aria-hidden>
                          {isOpen ? '▴' : '▾'}
                        </span>
                      </div>
                      <p
                        className={`text-xl font-bold ${
                          d.win_rate >= 0.5 ? 'text-green-400' : 'text-red-400'
                        }`}
                      >
                        {Math.round(d.win_rate * 100)}%
                      </p>
                      <div className="text-xs mt-1 space-y-0.5" style={{ color: 'var(--text-secondary)' }}>
                        <p className="inline-flex items-center gap-1">
                          {d.games} games &middot; {d.avg_cpl} CPL
                          <span className="pointer-events-auto relative">
                            <InfoTip label="CPL in this bucket">
                              Average centipawn loss across your moves in games against opponents in
                              this rating range.
                            </InfoTip>
                          </span>
                        </p>
                        <p className="font-mono">
                          <span className="text-green-400">+{d.wins}</span>{' '}
                          <span style={{ color: 'var(--text-muted)' }}>={d.draws}</span>{' '}
                          <span className="text-red-400">-{d.losses}</span>
                        </p>
                      </div>
                    </div>
                  </div>
                  {isOpen && (
                    <BucketGames playerId={id!} bucket={d} range={range} />
                  )}
                </div>
              )
            })}
          </div>
        </>
      )}

      <RatingOverTime playerId={id!} range={range} timeClass={timeClass} />
    </div>
  )
}

// Your rating after each game, one tempo at a time: chess.com and Lichess
// keep a separate rating per tempo, so the lines are never mixed or averaged.
function RatingOverTime({
  playerId,
  range,
  timeClass,
}: {
  playerId: string
  range: TimeRange
  timeClass: TimeClassFilter
}) {
  const from = useFromHere()
  // With "All" tempos the shown tempo lives in the URL (?ratingTempo=).
  const [params, setParams] = useSearchParams()
  const setRatingTempo = (tc: string) => {
    const next = new URLSearchParams(params)
    next.set('ratingTempo', tc)
    setParams(next, { replace: true })
  }

  const query = useQuery({
    queryKey: ['ratingHistory', playerId, range, timeClass],
    queryFn: () => getRatingHistory(playerId, range, timeClass),
  })
  const provider = usePlayerProvider(playerId)

  const heading = (
    <h2 className="text-lg font-semibold mb-1 inline-flex items-center gap-1.5" style={{ color: 'var(--text-primary)' }}>
      Rating over time
      <InfoTip label="About the rating line">
        Your {provider ? `${providerName(provider)} ` : ''}rating after each game, analysed or not. Every tempo
        has its own rating pool, so each tempo is shown on its own and never
        averaged with the others. The change is your rating after the last
        game in the range minus the rating after the first.
      </InfoTip>
    </h2>
  )

  if (query.isLoading) {
    return (
      <section className="mt-10">
        {heading}
        <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
      </section>
    )
  }
  if (query.isError) {
    return (
      <section className="mt-10">
        {heading}
        <QueryError
          message="Couldn't load your rating history."
          error={query.error}
          onRetry={() => query.refetch()}
        />
      </section>
    )
  }

  const data = query.data!
  const urlTempo = params.get('ratingTempo')
  const shown = timeClass !== 'all'
    ? timeClass
    : urlTempo && data.series[urlTempo] ? urlTempo : data.default
  const series = shown ? data.series[shown] : undefined
  const points = (series?.points ?? []).flatMap((p) => (p.played_at
    ? [{ t: parseTimestamp(p.played_at).getTime(), rating: p.rating }]
    : []))
  const times = points.map((p) => p.t)
  const axis = times.length > 0 ? timeAxisTicks(Math.min(...times), Math.max(...times)) : null

  return (
    <section className="mt-10">
      {heading}
      {timeClass === 'all' && data.time_classes.length > 1 && (
        <div className="flex items-center gap-3 mb-3 mt-1 flex-wrap">
          <span className="text-xs uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
            Show
          </span>
          <SegmentedControl
            label="Tempo of the rating line"
            value={shown ?? ''}
            onChange={setRatingTempo}
            options={data.time_classes.map((t) => ({
              value: t.time_class,
              label: `${timeClassLabel(t.time_class)} (${t.games})`,
            }))}
          />
        </div>
      )}
      {!series || !shown ? (
        <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
          No rated games in this range{timeClass !== 'all' ? ` for ${timeClass}` : ''}. Pick a
          wider range or another tempo.
        </p>
      ) : (
        <>
          <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
            {timeClassLabel(shown)}: {series.points.length.toLocaleString()} rated game
            {series.points.length === 1 ? '' : 's'} in this range.
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mb-4">
            <RatingStat label="Highest" point={series.highest} from={from} />
            <RatingStat label="Lowest" point={series.lowest} from={from} />
            <div
              className="rounded-lg p-4 border"
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
            >
              <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>Change over the range</p>
              <p
                className="text-2xl font-bold"
                style={{
                  color: series.change > 0
                    ? 'var(--result-win)'
                    : series.change < 0 ? 'var(--result-loss)' : 'var(--text-primary)',
                }}
              >
                {series.change > 0 ? '+' : series.change < 0 ? '−' : '±'}{Math.abs(series.change)}
              </p>
              <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
                {series.first.rating} ({formatDate(series.first.played_at)}) → {series.last.rating}{' '}
                ({formatDate(series.last.played_at)})
              </p>
            </div>
          </div>
          <div
            className="rounded-lg p-4 border"
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', height: 320 }}
          >
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={points}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                {/* A time axis: the distance between two games is the time
                    between them. */}
                <XAxis
                  dataKey="t"
                  type="number"
                  scale="time"
                  domain={['dataMin', 'dataMax']}
                  ticks={axis?.ticks}
                  tickFormatter={(v: number) => formatAxisDate(v, axis?.unit ?? 'day')}
                  tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
                />
                <YAxis
                  domain={['dataMin - 20', 'dataMax + 20']}
                  allowDecimals={false}
                  tick={{ fill: 'var(--chart-axis)' }}
                />
                <Tooltip
                  contentStyle={{
                    background: 'var(--tooltip-bg)',
                    border: '1px solid var(--tooltip-border)',
                    color: 'var(--text-primary)',
                  }}
                  labelFormatter={(v) => formatDate(new Date(Number(v)))}
                  formatter={(v) => [String(v), `${timeClassLabel(shown)} rating`]}
                />
                {/* A step: the rating after a game holds until the next
                    one, also through months without games. */}
                <Line
                  type="stepAfter"
                  dataKey="rating"
                  stroke="#818cf8"
                  strokeWidth={2}
                  dot={series.points.length <= 40 ? { r: 2 } : false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </section>
  )
}

function RatingStat({ label, point, from }: { label: string; point: RatingPoint; from: string }) {
  return (
    <div
      className="rounded-lg p-4 border"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>{label}</p>
      <p className="text-2xl font-bold text-indigo-400">{point.rating}</p>
      <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
        after the game of{' '}
        <Link
          to={gameHref(point.game_id)}
          state={{ from }}
          className="text-indigo-400 hover:text-indigo-300"
        >
          {formatDate(point.played_at) || 'unknown date'}
        </Link>
      </p>
    </div>
  )
}

function BucketGames({
  playerId,
  bucket,
  range,
}: {
  playerId: string
  bucket: RatingBucket
  range: TimeRange
}) {
  // Mirror the analytics filter so the drill-down count matches the header:
  // analyzed games only, restricted to the active time range and tempo.
  const [timeClass] = useTimeClass()
  const from = useFromHere()
  const q = useQuery({
    queryKey: ['games', playerId, 'rating', bucket.bucket, range, timeClass],
    queryFn: () =>
      listGames(playerId, {
        opp_rating_min: bucket.low,
        opp_rating_max: bucket.high,
        analyzed: true,
        played_from: rangeToPlayedFrom(range),
        time_class: timeClass === 'all' ? undefined : timeClass,
        limit: 100,
      }),
  })

  if (q.isLoading) {
    return (
      <div className="px-3 pb-3 text-xs" style={{ color: 'var(--text-muted)' }}>
        Loading…
      </div>
    )
  }
  if (q.isError) {
    return (
      <QueryError
        compact
        message="Could not load these games."
        error={q.error}
        onRetry={() => q.refetch()}
      />
    )
  }

  const games = q.data?.games ?? []
  if (games.length === 0) {
    return (
      <div className="px-3 pb-3 text-xs" style={{ color: 'var(--text-muted)' }}>
        No games.
      </div>
    )
  }

  return (
    <div
      className="px-3 pb-3 border-t pt-2 space-y-1 max-h-64 overflow-y-auto"
      style={{ borderColor: 'var(--border)' }}
    >
      {games.map((g) => {
        const oppRating =
          g.user_color === 'white' ? g.black_rating : g.white_rating
        return (
          <GameRow
            key={g.id}
            variant="compact"
            to={gameHref(g.id, 'first-error')}
            from={from}
            title="Opens at your first error in this game"
            userColor={g.user_color}
            result={g.user_result}
            playedAt={g.played_at}
            players={`vs ${g.user_color === 'white' ? g.black_username : g.white_username}${
              oppRating ? ` (${oppRating})` : ''}`}
          />
        )
      })}
    </div>
  )
}
