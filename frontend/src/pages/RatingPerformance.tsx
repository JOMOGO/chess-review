import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, Legend,
  LineChart, Line, CartesianGrid, LabelList,
} from 'recharts'
import {
  getRatingHistory, getRatingPerformance, listGames,
  type Provider, type RatingBucket, type RatingPoint, type TimeClassFilter, type TimeRange,
} from '../api/client'
import SegmentedControl from '../components/SegmentedControl'
import {
  formatAxisDate, formatDate, parseTimestamp, timeAxisTicks, timeClassLabel,
} from '../lib/format'
import { isProvider, providerName, providersName, toProvider } from '../lib/provider'
import { usePlayerProviders } from '../lib/usePlayerData'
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
import FilterGroup from '../components/FilterGroup'
import { usePageWidth } from '../lib/pageWidth'
import { useMinWidth } from '../lib/useMinWidth'
import { GameRowSkeleton } from '../components/GameRow'
import {
  ChartSkeleton, LoadingRegion, Skeleton, SkeletonCard, SkeletonText,
} from '../components/Skeleton'

const BUCKET_CHART_HEIGHT = 'h-[350px] 2xl:h-[400px]'
// Auto-fill columns: two at 400 px, five at 1280 (so five buckets share one
// row), up to seven at 1800. `items-start`: an opened bucket grows on its own
// instead of stretching its neighbours.
const BUCKET_GRID = 'card-grid card-grid-fit gap-3 items-start [--card-min:10rem] md:[--card-min:14rem]'
// The games of an opened bucket, under its figures.
const BUCKET_GAMES_BOX = 'px-3 pb-3 border-t pt-2 space-y-1'
// The rating line: three figures above the chart; from 2xl in a column
// beside it. Below sm each figure is one slim row.
const RATING_LINE_GRID = 'grid grid-cols-1 gap-y-4 gap-x-3 2xl:grid-cols-[18rem_minmax(0,1fr)] 2xl:items-start'
const RATING_STATS_GRID = 'grid grid-cols-1 sm:grid-cols-3 2xl:grid-cols-1 gap-2 sm:gap-3'
const RATING_CHART_HEIGHT = 'h-[320px] 2xl:h-[340px]'

export default function RatingPerformance() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // The open bucket lives in the URL (?bucket=, with ?provider= for the
  // source whose bucket it is), so "Back" from a game returns to it. A
  // rating-wall recommendation links here the same way.
  const [params, setParams] = useSearchParams()
  const openBucket = params.get('bucket')
  const urlProvider = params.get('provider')
  const openProvider = isProvider(urlProvider) ? urlProvider : null
  const setOpenBucket = (bucket: RatingBucket | null) => {
    const next = new URLSearchParams(params)
    if (bucket) {
      next.set('bucket', bucket.bucket)
      next.set('provider', bucket.provider)
    } else {
      // ?provider= stays: it also chose the rating line below.
      next.delete('bucket')
    }
    setParams(next, { replace: true })
  }
  const playerProviders = usePlayerProviders(id)
  // More bucket cards per row, and the rating line beside its figures, on a
  // wide screen.
  usePageWidth('wide')
  // Below sm the bar chart gets slanted bucket names (all of them) and
  // leaves out the axis titles; the legend names the axes.
  const narrow = !useMinWidth(640)

  const query = useQuery({
    queryKey: ['ratingPerformance', id, range, timeClass],
    queryFn: () => getRatingPerformance(id!, range, timeClass),
    enabled: !!id,
  })

  const data = query.data ?? []

  // The page's top, also while its data loads.
  const header = (severalSources: boolean) => (
    <>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        ♜ Performance by Rating
      </h1>
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        How you perform against opponents of different strengths. Click a bucket to drill into those games.
        {severalSources && (
          <>
            {' '}chess.com and Lichess ratings are different scales, so each site has its own
            rating brackets and its own rating line.
          </>
        )}
      </p>

      <div className="filter-row mb-5">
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
    </>
  )

  if (query.isLoading) {
    // Until the buckets come, the sources come from the player record.
    const several = (playerProviders?.length ?? 0) > 1
    return (
      <div>
        {header(several)}
        <LoadingRegion label="Loading...">
          <ChartSkeleton className={`${BUCKET_CHART_HEIGHT} mb-6`} />
          <div className={BUCKET_GRID}>
            {[0, 1, 2, 3, 4].map((i) => (
              <SkeletonCard key={i} className="p-3">
                <SkeletonText className="text-xs leading-6 w-20" />
                <SkeletonText className="text-xl font-bold w-12" />
                <div className="text-xs mt-1 space-y-0.5">
                  <SkeletonText className="w-28" />
                  <SkeletonText className="w-20" />
                </div>
              </SkeletonCard>
            ))}
          </div>
        </LoadingRegion>
        <RatingOverTime
          playerId={id!}
          range={range}
          timeClass={timeClass}
          severalSources={several}
          preferredProvider={openProvider}
        />
      </div>
    )
  }
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />

  // The buckets per source, in the order the backend sends them (chess.com
  // first). chess.com's and Lichess's ratings are different scales, so each
  // source gets its own chart and cards; a one-source player sees one block
  // without a heading, as before.
  const blocks: { provider: Provider; rows: RatingBucket[] }[] = []
  for (const d of data) {
    const p = toProvider(d.provider)
    const block = blocks.find((b) => b.provider === p)
    if (block) block.rows.push(d)
    else blocks.push({ provider: p, rows: [d] })
  }
  const severalSources = (playerProviders?.length ?? 0) > 1 || blocks.length > 1
  // Without ?provider= (an older link), the bucket opens in the first source
  // that has it.
  const bucketProvider = openProvider
    ?? blocks.find((b) => b.rows.some((r) => r.bucket === openBucket))?.provider
    ?? null

  return (
    <div>
      {header(severalSources)}

      {data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No analyzed games with a known opponent rating in this range and
          tempo. Pick a wider range or another tempo.
        </AnalysisEmpty>
      ) : (
        blocks.map((b) => (
          <BucketBlock
            key={b.provider}
            playerId={id!}
            provider={b.provider}
            rows={b.rows}
            severalSources={severalSources}
            openBucket={bucketProvider === b.provider ? openBucket : null}
            onToggle={setOpenBucket}
            range={range}
            narrow={narrow}
          />
        ))
      )}

      <RatingOverTime
        playerId={id!}
        range={range}
        timeClass={timeClass}
        severalSources={severalSources}
        preferredProvider={openProvider}
      />
    </div>
  )
}

// One source's buckets: the chart and a card per bucket. With two sources it
// gets a heading naming the source and every card names it too.
function BucketBlock({
  playerId,
  provider,
  rows,
  severalSources,
  openBucket,
  onToggle,
  range,
  narrow,
}: {
  playerId: string
  provider: Provider
  rows: RatingBucket[]
  severalSources: boolean
  openBucket: string | null
  onToggle: (bucket: RatingBucket | null) => void
  range: TimeRange
  narrow: boolean
}) {
  const id = playerId
  const data = rows
  const site = providerName(provider)
  const chartData = data.map((d) => ({
    bucket: d.bucket,
    'Win %': Math.round(d.win_rate * 100),
    'Avg CPL': d.avg_cpl,
    Games: d.games,
  }))
  const axisTick = narrow
    ? { fill: 'var(--chart-axis)', fontSize: 11 }
    : { fill: 'var(--chart-axis)' }

  return (
        <section className={severalSources ? 'mb-8' : undefined}
          aria-label={severalSources ? `Performance by opponent rating on ${site}` : undefined}>
          {severalSources && (
            <h2 className="text-lg font-semibold mb-2" style={{ color: 'var(--text-primary)' }}>
              On {site}{' '}
              <span className="text-sm font-normal" style={{ color: 'var(--text-secondary)' }}>
                · opponents&apos; {site} ratings
              </span>
            </h2>
          )}
          <div
            className={`rounded-lg p-4 mb-6 border ${BUCKET_CHART_HEIGHT}`}
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
          >
            <ResponsiveContainer width="100%" height="100%">
              {/* Two measures with their own scale: the win rate (0-100%)
                  on the left axis, the average CPL on the right. A win
                  rate of 0 keeps a sliver of a bar and a "0%" label, so it
                  doesn't read as missing data. */}
              <BarChart
                data={chartData}
                margin={narrow ? { top: 16, right: 0, left: 0, bottom: 0 } : { top: 16, right: 8, left: 8, bottom: 0 }}
              >
                <XAxis
                  dataKey="bucket"
                  interval={narrow ? 0 : 'preserveEnd'}
                  angle={narrow ? -45 : 0}
                  textAnchor={narrow ? 'end' : 'middle'}
                  height={narrow ? 56 : 30}
                  tick={axisTick}
                />
                <YAxis
                  yAxisId="win"
                  domain={[0, 100]}
                  width={narrow ? 44 : 60}
                  tickFormatter={(v: number) => `${v}%`}
                  tick={axisTick}
                  label={narrow ? undefined : { value: 'Win rate (%)', angle: -90, position: 'insideLeft', fill: 'var(--chart-axis)', fontSize: 12, style: { textAnchor: 'middle' } }}
                />
                <YAxis
                  yAxisId="cpl"
                  orientation="right"
                  width={narrow ? 36 : 60}
                  tick={axisTick}
                  label={narrow ? undefined : { value: 'Average CPL (centipawns)', angle: 90, position: 'insideRight', fill: 'var(--chart-axis)', fontSize: 12, style: { textAnchor: 'middle' } }}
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

          {/* Auto-fill columns: two at 400 px, five at 1280 (so five
              buckets share one row), up to seven at 1800. `items-start`:
              an opened bucket grows on its own instead of stretching its
              neighbours. */}
          <div className={BUCKET_GRID}>
            {data.map((d) => {
              const isOpen = openBucket === d.bucket
              return (
                <div
                  key={`${d.provider}:${d.bucket}`}
                  // Narrow (two small columns): an opened bucket takes the
                  // whole row, so its games have room for the names.
                  className={`rounded-lg border overflow-hidden ${isOpen ? 'col-span-full md:col-span-1' : ''}`}
                  style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
                >
                  {/* The whole summary toggles the bucket's games. The button
                      is laid over it (not around it) so the InfoTip inside
                      stays a button of its own, not one nested in another. */}
                  <div className="relative p-3">
                    <button
                      type="button"
                      onClick={() => onToggle(isOpen ? null : d)}
                      aria-expanded={isOpen}
                      aria-label={`Opponents rated ${d.bucket}${severalSources ? ` on ${site}` : ''}: ${Math.round(d.win_rate * 100)}% won, ${d.games} games. ${isOpen ? 'Hide' : 'Show'} the games`}
                      className="absolute inset-0 w-full h-full rounded-lg"
                    />
                    <div className="pointer-events-none">
                      <div className="flex items-center justify-between">
                        <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
                          {d.bucket}{severalSources ? ` · ${site}` : ''}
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
                    <BucketGames playerId={id} bucket={d} range={range} />
                  )}
                </div>
              )
            })}
          </div>
        </section>
  )
}

// A figure of the rating line (highest, lowest, change). Below sm one slim
// row (label, value and detail side by side, wrapping as needed); from sm a
// small card with the three stacked.
const STAT_CARD_CLASS =
  'rounded-lg border p-3 sm:p-4 flex flex-wrap items-baseline gap-x-3 sm:block'

// Your rating after each game, one series at a time: chess.com and Lichess
// keep a separate rating per tempo, and the two sites' ratings are different
// scales, so a series is one source's one tempo and the lines are never mixed
// or averaged.
function RatingOverTime({
  playerId,
  range,
  timeClass,
  severalSources,
  preferredProvider,
}: {
  playerId: string
  range: TimeRange
  timeClass: TimeClassFilter
  /** The player has accounts at both sources: every label names its source. */
  severalSources: boolean
  /** The source chosen on the page (?provider=, e.g. from a recommendation):
   * its series is shown first when no series was chosen. */
  preferredProvider: Provider | null
}) {
  const from = useFromHere()
  // The shown series lives in the URL (?ratingTempo=, the series key
  // "<provider>:<tempo>"; an older link holds only the tempo).
  const [params, setParams] = useSearchParams()
  const setRatingTempo = (key: string) => {
    const next = new URLSearchParams(params)
    next.set('ratingTempo', key)
    setParams(next, { replace: true })
  }

  const query = useQuery({
    queryKey: ['ratingHistory', playerId, range, timeClass],
    queryFn: () => getRatingHistory(playerId, range, timeClass),
  })
  const providers = usePlayerProviders(playerId)

  const heading = (
    <h2 className="text-lg font-semibold mb-1 inline-flex items-center gap-1.5" style={{ color: 'var(--text-primary)' }}>
      Rating over time
      <InfoTip label="About the rating line">
        {severalSources ? (
          <>
            Your chess.com and Lichess ratings after each game, analysed or not.
            The two sites&apos; ratings are different scales and every tempo has its
            own rating pool, so each site&apos;s tempo is shown on its own and never
            averaged with the others. The change is your rating after the last
            game in the range minus the rating after the first.
          </>
        ) : (
          <>
            Your {providers ? `${providersName(providers)} ` : ''}rating after each game, analysed or not. Every tempo
            has its own rating pool, so each tempo is shown on its own and never
            averaged with the others. The change is your rating after the last
            game in the range minus the rating after the first.
          </>
        )}
      </InfoTip>
    </h2>
  )

  if (query.isLoading) {
    return (
      <section className="mt-10">
        {heading}
        <LoadingRegion label="Loading...">
          {/* The choice of series (shown when there is more than one). */}
          <Skeleton className="h-[26px] w-72 max-w-full mt-1 mb-3" />
          <SkeletonText className="text-sm w-72 mb-3" />
          <div className={RATING_LINE_GRID}>
            <div className={RATING_STATS_GRID}>
              {[0, 1, 2].map((i) => (
                <SkeletonCard key={i} className={STAT_CARD_CLASS}>
                  <SkeletonText className="text-sm w-24" />
                  <SkeletonText className="text-2xl font-bold w-16" />
                  <SkeletonText className="text-xs w-36 sm:mt-0.5" />
                </SkeletonCard>
              ))}
            </div>
            <ChartSkeleton className={`min-w-0 ${RATING_CHART_HEIGHT}`} />
          </div>
        </LoadingRegion>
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
  // The series key in the URL; an older link names only the tempo (its first
  // series); then the series of the source chosen on the page; then the one
  // with the most games.
  const fromUrl = urlTempo
    ? (data.series[urlTempo] ? urlTempo : data.time_classes.find((t) => t.time_class === urlTempo)?.key)
    : undefined
  const preferred = preferredProvider
    ? data.time_classes.find((t) => t.provider === preferredProvider)?.key
    : undefined
  const shown = fromUrl ?? preferred ?? data.default
  const series = shown ? data.series[shown] : undefined
  // "Blitz", or "Lichess Blitz" when the player has both sources: every
  // number below then names its source.
  const seriesLabel = (provider: string, tc: string) => (
    severalSources ? `${providerName(provider)} ${timeClassLabel(tc)}` : timeClassLabel(tc)
  )
  const site = series && severalSources ? ` on ${providerName(series.provider)}` : ''
  const points = (series?.points ?? []).flatMap((p) => (p.played_at
    ? [{ t: parseTimestamp(p.played_at).getTime(), rating: p.rating }]
    : []))
  const times = points.map((p) => p.t)
  const axis = times.length > 0 ? timeAxisTicks(Math.min(...times), Math.max(...times)) : null

  return (
    <section className="mt-10">
      {heading}
      {data.time_classes.length > 1 && (
        <div className="filter-row mb-3 mt-1">
          <FilterGroup label="Show">
            <SegmentedControl
              label={severalSources ? 'Site and tempo of the rating line' : 'Tempo of the rating line'}
              value={shown ?? ''}
              onChange={setRatingTempo}
              options={data.time_classes.map((t) => ({
                value: t.key,
                label: `${seriesLabel(t.provider, t.time_class)} (${t.games})`,
              }))}
            />
          </FilterGroup>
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
            {seriesLabel(series.provider, series.time_class)}: {series.points.length.toLocaleString()} rated game
            {series.points.length === 1 ? '' : 's'} in this range.
          </p>
          {/* The three figures above the line; from 2xl in a column beside
              it. Below sm each figure is one slim row. */}
          <div className={RATING_LINE_GRID}>
            <div className={RATING_STATS_GRID}>
              <RatingStat label={`Highest${site}`} point={series.highest} from={from} />
              <RatingStat label={`Lowest${site}`} point={series.lowest} from={from} />
              <div
                className={STAT_CARD_CLASS}
                style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
              >
                <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>Change over the range{site}</p>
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
                <p className="text-xs sm:mt-0.5" style={{ color: 'var(--text-muted)' }}>
                  {series.first.rating} ({formatDate(series.first.played_at)}) → {series.last.rating}{' '}
                  ({formatDate(series.last.played_at)})
                </p>
              </div>
            </div>
            <div
              className={`rounded-lg p-4 border min-w-0 ${RATING_CHART_HEIGHT}`}
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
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
                    formatter={(v) => [String(v), `${seriesLabel(series.provider, series.time_class)} rating`]}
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
          </div>
        </>
      )}
    </section>
  )
}

function RatingStat({ label, point, from }: { label: string; point: RatingPoint; from: string }) {
  return (
    <div
      className={STAT_CARD_CLASS}
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>{label}</p>
      <p className="text-2xl font-bold text-indigo-400">{point.rating}</p>
      <p className="text-xs sm:mt-0.5" style={{ color: 'var(--text-muted)' }}>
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
    queryKey: ['games', playerId, 'rating', bucket.provider, bucket.bucket, range, timeClass],
    queryFn: () =>
      listGames(playerId, {
        // The bucket is one source's ratings: only that source's games.
        provider: bucket.provider,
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
      <LoadingRegion label="Loading…" className={BUCKET_GAMES_BOX} style={{ borderColor: 'var(--border)' }}>
        {[0, 1, 2].map((i) => <GameRowSkeleton key={i} variant="compact" />)}
      </LoadingRegion>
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
      className={`${BUCKET_GAMES_BOX} max-h-64 overflow-y-auto`}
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
