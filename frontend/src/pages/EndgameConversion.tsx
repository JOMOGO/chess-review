import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, Cell, LabelList,
} from 'recharts'
import {
  getEndgames, getEndgameExamples,
  type EndgameBucket,
} from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { ExampleCardSkeleton } from '../components/ExampleCard'
import { ChartSkeleton, LoadingRegion, StatCardSkeleton } from '../components/Skeleton'
import { colorIcon, formatDate } from '../lib/format'
import { beforeMove, gameHref, useFromHere } from '../lib/gameLinks'
import { usePageWidth } from '../lib/pageWidth'
import { useMinWidth } from '../lib/useMinWidth'

const SUMMARY_GRID = 'grid grid-cols-2 md:grid-cols-4 gap-3 mb-6'
// Auto-fill columns: two at 400 px, three at 1280 (as before), four to five
// on a wide screen. The minimum steps up at lg so the cards don't get
// narrower than at 1280.
const BUCKET_GRID = 'card-grid gap-3 mb-6 [--card-min:10rem] md:[--card-min:14rem] lg:[--card-min:19.5rem]'
// Two columns of games on a wide screen.
const EXAMPLES_GRID = 'grid grid-cols-1 gap-1.5 2xl:grid-cols-2'

function bucketLabel(bucket: string): string {
  // KRPvKR -> "K+R+P vs K+R" for readability
  const [mine, theirs] = bucket.split('v')
  const fmt = (s: string) =>
    s.split('').reduce<string[]>((acc, ch) => {
      if (acc.length && acc[acc.length - 1].slice(-1) === ch) {
        acc[acc.length - 1] = acc[acc.length - 1] + ch
      } else {
        acc.push(ch)
      }
      return acc
    }, []).join('+')
  return `${fmt(mine)} vs ${fmt(theirs)}`
}

function conversionColor(rate: number): string {
  if (rate >= 0.85) return '#22c55e'  // green — converting well
  if (rate >= 0.6) return '#84cc16'   // lime
  if (rate >= 0.4) return '#f59e0b'   // amber
  return '#ef4444'                    // red — leaking won games
}

export default function EndgameConversion() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // The selected endgame lives in the URL (?bucket=), so "Back" from a game
  // and links from a recommendation land on it.
  const [params, setParams] = useSearchParams()
  const selected = params.get('bucket')
  const setSelected = (bucket: string | null) => {
    const next = new URLSearchParams(params)
    if (bucket) next.set('bucket', bucket)
    else next.delete('bucket')
    setParams(next, { replace: true })
  }
  const from = useFromHere()
  // Up to six columns of endgame cards on a wide screen.
  usePageWidth('wide')
  // Below lg the bars lie down: one row per endgame with its name beside it,
  // instead of thirty narrow columns whose names drop out.
  const horizontalChart = !useMinWidth(1024)

  const summaryQuery = useQuery({
    queryKey: ['endgames', id, range, timeClass],
    queryFn: () => getEndgames(id!, 1, range, timeClass),
    enabled: !!id,
  })

  const examplesQuery = useQuery({
    queryKey: ['endgameExamples', id, selected, range, timeClass],
    queryFn: () => getEndgameExamples(id!, selected!, 20, range, timeClass),
    enabled: !!id && !!selected,
  })

  const data: EndgameBucket[] = summaryQuery.data ?? []
  const totalReached = data.reduce((s, d) => s + d.reached, 0)
  const totalConverted = data.reduce((s, d) => s + d.converted, 0)
  const overallRate = totalReached > 0 ? totalConverted / totalReached : 0

  const chartData = data.map((d) => ({
    label: bucketLabel(d.bucket),
    bucket: d.bucket,
    'Conversion %': Math.round(d.conversion_rate * 100),
    fill: conversionColor(d.conversion_rate),
  }))

  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Endgame Conversion
      </h1>
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        When you reach a won endgame &mdash; eval &ge; +200cp for at least 4
        consecutive plies in the endgame phase &mdash; how often do you
        actually win it?
      </p>

      <div className="filter-row mb-5">
        <RangeTempoFilters
          range={range}
          onRangeChange={setRange}
          timeClass={timeClass}
          onTimeClassChange={setTimeClass}
        />
        <span className="ml-auto text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          How is this detected?
          <InfoTip>
            We scan every analyzed game for the first ply where you have a
            sustained &ge;+200cp advantage in the endgame phase (4
            consecutive plies). The material on the board at that ply
            becomes the bucket. We then check whether you actually won
            the game.
          </InfoTip>
        </span>
      </div>

      {summaryQuery.isLoading ? (
        <LoadingRegion label="Loading...">
          <div className={SUMMARY_GRID}>
            <StatCardSkeleton label="text-xs" />
            <StatCardSkeleton label="text-xs" />
            <StatCardSkeleton className="p-4 col-span-2" label="text-xs" sub="text-xs mt-0.5" />
          </div>
          <div className={BUCKET_GRID}>
            {Array.from({ length: 9 }, (_, i) => (
              <StatCardSkeleton key={i} label="text-sm" sub="text-xs mt-0.5" />
            ))}
          </div>
          <ChartSkeleton className="mb-6 h-[280px] 2xl:h-[340px]" />
        </LoadingRegion>
      ) : summaryQuery.isError ? (
        <QueryError error={summaryQuery.error} onRetry={() => summaryQuery.refetch()} />
      ) : data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          None of your analyzed games in this range and tempo reached a won
          endgame (+2 or more for 4 plies in the endgame). Pick a wider range
          or another tempo.
        </AnalysisEmpty>
      ) : (
        <>
          <div className={SUMMARY_GRID}>
            <div
              className="rounded-lg p-4 border"
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
            >
              <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>Won endgames reached</p>
              <p className="text-2xl font-bold text-indigo-400">{totalReached}</p>
            </div>
            <div
              className="rounded-lg p-4 border"
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
            >
              <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>Converted to win</p>
              <p className="text-2xl font-bold text-indigo-400">{totalConverted}</p>
            </div>
            <div
              className="rounded-lg p-4 border col-span-2"
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
            >
              <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>Overall conversion rate</p>
              <p className="text-2xl font-bold" style={{ color: conversionColor(overallRate) }}>
                {Math.round(overallRate * 100)}%
              </p>
              <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
                {totalReached - totalConverted} game{totalReached - totalConverted === 1 ? '' : 's'} where you had a +2 endgame and didn&apos;t win
              </p>
            </div>
          </div>

          {/* Auto-fill columns: two at 400 px, three at 1280 (as before),
              four to five on a wide screen. The minimum steps up at lg so
              the cards don't get narrower than at 1280. */}
          <div className={BUCKET_GRID}>
            {data.map((d) => (
              // A column: the name at the top, the figures at the bottom,
              // so a row of cards lines up when one name wraps.
              <button
                key={d.bucket}
                type="button"
                aria-pressed={selected === d.bucket}
                onClick={() => setSelected(selected === d.bucket ? null : d.bucket)}
                className={`flex flex-col items-start text-left rounded-lg p-4 border transition-colors ${
                  selected === d.bucket ? 'border-indigo-500' : 'hover:border-indigo-500'
                }`}
                style={{
                  background: 'var(--bg-card)',
                  borderColor: selected === d.bucket ? '#6366f1' : 'var(--border)',
                }}
              >
                <p className="font-mono text-sm max-w-full" style={{ color: 'var(--text-secondary)' }}>
                  {bucketLabel(d.bucket)}
                </p>
                <div className="mt-auto pt-0.5">
                  <p
                    className="text-2xl font-bold"
                    style={{ color: conversionColor(d.conversion_rate) }}
                  >
                    {Math.round(d.conversion_rate * 100)}%
                  </p>
                  <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
                    {d.converted} / {d.reached} won
                  </p>
                </div>
              </button>
            ))}
          </div>

          <ConversionChart data={chartData} horizontal={horizontalChart} />

          {selected && (
            <div>
              <h2 className="text-lg font-semibold mb-3" style={{ color: 'var(--text-primary)' }}>
                {bucketLabel(selected)} &mdash; recent games
              </h2>
              {examplesQuery.isLoading ? (
                <LoadingRegion label="Loading..." className={EXAMPLES_GRID}>
                  {Array.from({ length: 6 }, (_, i) => <ExampleCardSkeleton key={i} />)}
                </LoadingRegion>
              ) : examplesQuery.isError ? (
                <QueryError
                  compact
                  message="Could not load these games."
                  error={examplesQuery.error}
                  onRetry={() => examplesQuery.refetch()}
                />
              ) : (examplesQuery.data ?? []).length === 0 ? (
                <p style={{ color: 'var(--text-muted)' }}>No examples in this range.</p>
              ) : (
                <div className={EXAMPLES_GRID}>
                  {(examplesQuery.data ?? []).map((ex) => (
                    <Link
                      key={ex.reach_id}
                      to={gameHref(ex.game_id, beforeMove(ex.entry_ply))}
                      state={{ from }}
                      className="block rounded-lg p-3 border hover:border-indigo-500 transition-colors"
                      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
                    >
                      <div className="flex justify-between items-center gap-3">
                        <div className="flex items-center gap-x-3 gap-y-1 flex-wrap min-w-0">
                          <span className="text-sm" style={{ color: 'var(--text-primary)' }}>
                            {colorIcon(ex.user_color)} ply {ex.entry_ply}
                          </span>
                          <span className="text-xs font-mono" style={{ color: 'var(--text-muted)' }}>
                            +{(ex.user_cp_at_entry / 100).toFixed(1)} at entry
                          </span>
                          {ex.converted ? (
                            <span className="text-xs px-2 py-0.5 rounded bg-green-500/20 text-green-400">
                              ✓ converted
                            </span>
                          ) : (
                            <span className="text-xs px-2 py-0.5 rounded bg-red-500/20 text-red-400">
                              ✕ {ex.user_result}
                            </span>
                          )}
                        </div>
                        <span className="text-xs shrink-0" style={{ color: 'var(--text-muted)' }}>
                          {ex.time_class}
                        </span>
                      </div>
                      <div className="flex justify-between gap-3 text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
                        <span className="min-w-0">{ex.opening_name ?? '?'}</span>
                        <span className="shrink-0 whitespace-nowrap">{formatDate(ex.played_at)}</span>
                      </div>
                    </Link>
                  ))}
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}

interface ChartRow {
  label: string
  bucket: string
  'Conversion %': number
  fill: string
}

/**
 * Conversion per endgame. Upright bars on a large window; below lg
 * (`horizontal`) one bar per row with the endgame's name beside it, the
 * chart as tall as the rows need, so every name stays readable.
 */
function ConversionChart({ data, horizontal }: { data: ChartRow[]; horizontal: boolean }) {
  const tooltip = (
    <Tooltip
      contentStyle={{
        background: 'var(--tooltip-bg)',
        border: '1px solid var(--tooltip-border)',
        color: 'var(--text-primary)',
      }}
      cursor={{ fill: 'rgba(99, 102, 241, 0.1)' }}
      formatter={(v) => [`${v}%`, 'Converted']}
    />
  )
  const cells = data.map((d) => <Cell key={d.bucket} fill={d.fill} />)
  // A conversion of 0 keeps a sliver of a bar and a "0%" label, so it
  // doesn't read as missing data.
  const zeroLabel = (position: 'top' | 'right') => (
    <LabelList
      dataKey="Conversion %"
      position={position}
      formatter={(v) => (Number(v) === 0 ? '0%' : '')}
      style={{ fill: 'var(--text-secondary)', fontSize: 11 }}
    />
  )
  const percentTicks = (v: number) => `${v}%`

  if (horizontal) {
    // 22 px per endgame plus room for the axis and the padding.
    return (
      <div
        className="rounded-lg p-4 border mb-6"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', height: data.length * 22 + 64 }}
      >
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} layout="vertical" margin={{ top: 0, right: 28, left: 0, bottom: 0 }}>
            <XAxis
              type="number"
              domain={[0, 100]}
              tickFormatter={percentTicks}
              tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
            />
            <YAxis
              type="category"
              dataKey="label"
              width="auto"
              interval={0}
              tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
            />
            {tooltip}
            <Bar dataKey="Conversion %" radius={[0, 4, 4, 0]} minPointSize={3}>
              {cells}
              {zeroLabel('right')}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    )
  }

  return (
    <div
      className="rounded-lg p-4 border mb-6 h-[280px] 2xl:h-[340px]"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 10, right: 10, left: 0, bottom: 30 }}>
          <XAxis
            dataKey="label"
            tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
            angle={-20}
            textAnchor="end"
            height={50}
          />
          <YAxis
            tick={{ fill: 'var(--chart-axis)' }}
            domain={[0, 100]}
            tickFormatter={percentTicks}
          />
          {tooltip}
          <Bar dataKey="Conversion %" radius={[4, 4, 0, 0]} minPointSize={3}>
            {cells}
            {zeroLabel('top')}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}
