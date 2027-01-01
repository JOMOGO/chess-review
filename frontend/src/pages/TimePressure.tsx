import type { ReactNode } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, Legend,
} from 'recharts'
import {
  CLOCKED_TIME_CLASSES, getMoveTimes, getTimePressure,
  type ClockedTimeClass, type MoveTimes, type TimePressureResponse, type TimeRange,
} from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import ExampleCard from '../components/ExampleCard'
import { CPL_EXPLANATION } from '../lib/explanations'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { beforeMove, gameHref, useFromHere } from '../lib/gameLinks'
import {
  formatClock, formatSpent, formatTimeControl, plural, timeClassLabel,
} from '../lib/format'
import FilterGroup from '../components/FilterGroup'
import {
  ChartSkeleton, LoadingRegion, Skeleton, SkeletonCard, SkeletonText,
} from '../components/Skeleton'
import { usePageWidth } from '../lib/pageWidth'
import ClockComparison from './ClockComparison'

export default function TimePressure() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  // Time pressure needs one tempo with a running clock, so this page keeps
  // its own choice, in the URL (?tempo=, also set by a link, e.g. from a
  // time-pressure recommendation); without it the app-wide tempo counts when
  // that is one. Without either (null) the backend picks the tempo with the
  // most clocked games in the range, until the user picks one in the menu.
  const [globalTimeClass] = useTimeClass()
  const [params, setParams] = useSearchParams()
  const chosen = clockedTempo(params.get('tempo')) ?? clockedTempo(globalTimeClass)
  // A time control belongs to one tempo, so its choice goes with it.
  const setTimeClass = (tempo: ClockedTimeClass) => {
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set('tempo', tempo)
      next.delete('control')
      return next
    }, { replace: true })
  }

  // On a wide screen the clock chart and the thinking-time table sit side
  // by side, and the quick errors take two columns.
  usePageWidth('wide')

  const query = useQuery({
    queryKey: ['timePressure', id, chosen, range],
    queryFn: () => getTimePressure(id!, chosen, range),
    enabled: !!id,
  })
  // The tempo shown: the user's choice, or the one the backend picked
  // (unknown until its data is there).
  const timeClass: ClockedTimeClass | null = chosen ?? query.data?.time_class ?? null

  // The header and the clock comparison keep their place in the tree while
  // the rest loads, so their controls keep the keyboard focus.
  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Time Pressure
      </h1>
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        Your clock beside your opponents&apos;, how your play changes as the
        clock runs down, and where your thinking time goes.
      </p>

      <div className="filter-row mb-6">
        <RangeTempoFilters range={range} onRangeChange={setRange} />
        {(timeClass || !query.isError) && (
          <FilterGroup label="Tempo" htmlFor={timeClass ? 'tp-tempo' : undefined}>
            {timeClass ? (
              <select
                id="tp-tempo"
                value={timeClass}
                onChange={(e) => setTimeClass(e.target.value as ClockedTimeClass)}
                className="px-2 py-1 text-xs rounded-md border"
                style={{
                  background: 'var(--bg-card)',
                  borderColor: 'var(--border)',
                  color: 'var(--text-primary)',
                }}
              >
                {CLOCKED_TIME_CLASSES.map((tc) => (
                  <option key={tc} value={tc}>{timeClassLabel(tc)}</option>
                ))}
              </select>
            ) : (
              <Skeleton className="w-20 h-[26px] rounded-md" />
            )}
          </FilterGroup>
        )}
      </div>

      {(timeClass || !query.isError) && (
        <ClockComparison playerId={id!} timeClass={timeClass} range={range} />
      )}

      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 mb-1">
        <h2 className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>
          Your play as the clock runs down
        </h2>
        <span className="text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          What is CPL?
          <InfoTip>{CPL_EXPLANATION}</InfoTip>
        </span>
      </div>
      <p className="text-sm mb-1 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        Your average CPL by the share of your starting time you had left when
        you moved (so 10% is 6 seconds in a 1-minute game and 90 seconds in a
        15-minute game). From here on every time control of the tempo counts.
      </p>

      {query.isLoading ? (
        <LoadingRegion label="Loading...">
          <SkeletonText className="text-xs w-full max-w-2xl mb-4" />
          <div className={BUCKET_ROW}>
            {[0, 1, 2, 3, 4].map((i) => (
              <SkeletonCard key={i} className={`${BUCKET_CARD} flex flex-col items-center`}>
                <SkeletonText className="text-xs w-16" />
                <SkeletonText className="text-xl font-bold w-10" />
                <SkeletonText className="text-xs w-28" />
              </SkeletonCard>
            ))}
          </div>
          <div className={`${MOVE_TIME_GRID} 2xl:grid-cols-2`}>
            <ChartSkeleton className={`min-w-0 ${CLOCK_CHART_HEIGHT}`} />
            <div className="min-w-0"><ThinkingTimeSkeleton /></div>
          </div>
        </LoadingRegion>
      ) : query.isError ? (
        <QueryError error={query.error} onRetry={() => query.refetch()} />
      ) : query.data && timeClass ? (
        <WholeTempo playerId={id!} timeClass={timeClass} range={range} pressure={query.data} />
      ) : null}
    </div>
  )
}

function clockedTempo(value: string | null): ClockedTimeClass | null {
  return (CLOCKED_TIME_CLASSES as string[]).includes(value ?? '')
    ? (value as ClockedTimeClass)
    : null
}

/** What covers every time control of the tempo: your play per share of the
 * clock left, and your thinking time. */
function WholeTempo({
  playerId,
  timeClass,
  range,
  pressure,
}: {
  playerId: string
  timeClass: ClockedTimeClass
  range: TimeRange
  pressure: TimePressureResponse
}) {
  const { buckets: data, skipped, time_controls: controls } = pressure

  const chartData = data.map((d) => ({
    bucket: d.bucket,
    'Avg CPL': Number(d.avg_cpl.toFixed(1)),
    'Blunder %': Number((d.blunder_rate * 100).toFixed(1)),
    'Sample Size': d.sample_size,
  }))

  return (
    <>
      <p className="text-xs mb-4 max-w-4xl" style={{ color: 'var(--text-muted)' }}>
        {plural(pressure.games, 'game')}
        {controls.length > 0 &&
          ` (${controls.map((c) => `${formatTimeControl(c.time_control)}: ${c.games}`).join(', ')})`}
        . Daily games have no running clock and are not part of this page.
        {skipped.total > 0 && (
          <>
            {' '}
            {plural(skipped.total, 'analysed game')} left out:
            {skipped.no_clock > 0 && ` ${skipped.no_clock} without clock data`}
            {skipped.no_clock > 0 && skipped.unknown_time_control > 0 && ','}
            {skipped.unknown_time_control > 0 &&
              ` ${skipped.unknown_time_control} with an unreadable time control`}
            .
          </>
        )}
      </p>

      {data.length === 0 ? (
        <AnalysisEmpty playerId={playerId}>
          No analyzed {timeClass} games with clock data in this range. Pick a
          wider range or another tempo.
        </AnalysisEmpty>
      ) : (
        // The clock buckets (only the non-empty ones come back): two per
        // row below md, an odd last one taking the whole row; from md all
        // in one row.
        <div className={BUCKET_ROW}>
          {data.map((d) => (
            <div
              key={d.bucket}
              className={`${BUCKET_CARD} text-center border`}
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
              title={d.label}
            >
              <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>
                {d.bucket} left
              </p>
              <p className="text-xl font-bold text-indigo-400">{d.avg_cpl.toFixed(0)}</p>
              <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
                {plural(d.sample_size, 'move')} · {plural(d.games, 'game')}
              </p>
            </div>
          ))}
        </div>
      )}

      <MoveTimeSections
        playerId={playerId}
        timeClass={timeClass}
        range={range}
        chart={data.length === 0 ? null : (
          <div
            className={`rounded-lg p-4 border min-w-0 ${CLOCK_CHART_HEIGHT}`}
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
          >
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" />
                <XAxis dataKey="bucket" tick={{ fill: 'var(--chart-axis)', fontSize: 12 }} />
                <YAxis tick={{ fill: 'var(--chart-axis)' }} />
                {/* Which line is which; the text in the theme's colour, the
                    swatch in the line's. */}
                <Legend
                  formatter={(value) => (
                    <span style={{ color: 'var(--chart-legend-text)' }}>
                      {value === 'Avg CPL' ? 'Average CPL' : 'Blunder rate (%)'}
                    </span>
                  )}
                />
                <Tooltip
                  contentStyle={{
                    background: 'var(--tooltip-bg)',
                    border: '1px solid var(--tooltip-border)',
                    color: 'var(--text-primary)',
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="Avg CPL"
                  stroke="var(--chart-series-1)"
                  strokeWidth={2}
                  dot={{ r: 4 }}
                />
                <Line
                  type="monotone"
                  dataKey="Blunder %"
                  stroke="var(--text-danger)"
                  strokeWidth={2}
                  dot={{ r: 4 }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      />
    </>
  )
}

// The clock buckets (only the non-empty ones come back): two per row below
// md, an odd last one taking the whole row; from md all in one row.
const BUCKET_ROW = 'flex flex-wrap gap-3 mb-8'
const BUCKET_CARD = 'grow basis-[calc(50%_-_0.375rem)] md:basis-0 min-w-0 rounded-lg p-3'
const CLOCK_CHART_HEIGHT = 'h-[350px]'
// The clock chart and the thinking-time table; side by side from 2xl.
const MOVE_TIME_GRID = 'grid grid-cols-1 gap-x-6 gap-y-10 items-start'

/** "Thinking time and errors" while it loads: heading, line and the table. */
function ThinkingTimeSkeleton() {
  return (
    <div>
      <SkeletonText className="text-lg font-semibold w-56 mb-1" />
      <SkeletonText className="text-sm w-full max-w-md mb-3" />
      <SkeletonCard className="mb-3">
        <div className="px-3 py-2 text-xs flex justify-between gap-6">
          <SkeletonText className="w-40" />
          <SkeletonText className="w-48" />
        </div>
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} className="border-t px-3 py-2 text-sm flex justify-between gap-6"
            style={{ borderColor: 'var(--border)' }}>
            <SkeletonText className="w-44" />
            <SkeletonText className="w-56" />
          </div>
        ))}
      </SkeletonCard>
      <SkeletonText className="text-xs w-full max-w-lg mb-4" />
    </div>
  )
}

const PHASE_LABEL: Record<string, string> = {
  opening: 'Opening',
  middlegame: 'Middlegame',
  endgame: 'Endgame',
}

const rate = (x: number | null) => (x == null ? '–' : `${(x * 100).toFixed(1)}%`)
const share = (x: number | null | undefined) => (x == null ? '–' : `${Math.round(x * 100)}%`)

// Thinking time per move: how your errors split by the time you took, and
// how you spend the clock over the game. Its own query, so it shows even
// when the clock buckets above are empty.
//
// It also lays out the clock chart of the page (`chart`, null without clock
// buckets): above the thinking-time table, and from 2xl beside it when both
// are there. The quick errors and the time over the game follow below.
function MoveTimeSections({
  playerId,
  timeClass,
  range,
  chart,
}: {
  playerId: string
  timeClass: ClockedTimeClass
  range: TimeRange
  chart: ReactNode
}) {
  const query = useQuery({
    queryKey: ['moveTimes', playerId, timeClass, range],
    queryFn: () => getMoveTimes(playerId, timeClass, range),
  })

  // Data to show: not while loading, after an error or without moves.
  const data = !query.isLoading && !query.isError && query.data && query.data.moves > 0
    ? query.data
    : null
  let thinking: ReactNode
  if (query.isLoading) {
    thinking = (
      <LoadingRegion label="Loading thinking times...">
        <ThinkingTimeSkeleton />
      </LoadingRegion>
    )
  } else if (query.isError) {
    thinking = (
      <QueryError
        message="Couldn't load your thinking times."
        error={query.error}
        onRetry={() => query.refetch()}
      />
    )
  } else if (!data) {
    thinking = (
      <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
        No move times for analysed {timeClass} games in this range, so there is
        nothing to say about your thinking time yet.
      </p>
    )
  } else {
    thinking = <ThinkingTime data={data} />
  }
  const sideBySide = chart != null && data != null

  return (
    <>
      <div
        className={`${MOVE_TIME_GRID} ${chart == null ? 'mt-10' : ''} ${
          sideBySide ? '2xl:grid-cols-2' : ''}`}
      >
        {chart}
        <div className="min-w-0">{thinking}</div>
      </div>
      {data && (
        <>
          <QuickErrors data={data} />
          <TimeOverTheGame data={data} />
        </>
      )}
    </>
  )
}

function ThinkingTime({ data }: { data: MoveTimes }) {
  return (
    <section>
      <h2
        className="text-lg font-semibold mb-1 inline-flex items-center gap-1.5"
        style={{ color: 'var(--text-primary)' }}
      >
        Thinking time and errors
        <InfoTip label="About thinking time" wide>
          <span className="block">
            <strong>Your usual time</strong> is your average time per move in
            games of the same time control (in this range), so a 10-minute and
            a 30-minute game are each measured against their own budget.
          </span>
          <span className="block mt-1">
            Each of your moves is put in a bucket by the time you spent on it
            relative to that. <strong>Errors</strong> are your mistakes,
            blunders and misses. Only analysed games count.
          </span>
          <span className="block mt-1">
            Long thinks tend to happen in hard positions, so a higher error rate
            on slow moves is common; it does not mean that thinking longer hurts.
          </span>
        </InfoTip>
      </h2>
      <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
        How your errors split by thinking time, over {plural(data.moves, 'move')} in{' '}
        {plural(data.games, `analysed ${data.time_class} game`)}.
      </p>

      {/* Below sm each bucket's description goes under its range, so the
          table fits a narrow window; if it still doesn't, it scrolls on its
          own. */}
      <div
        className="scroll-x rounded-lg border mb-3"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      >
        <table className="w-full text-sm">
          <thead>
            <tr className="text-xs text-left" style={{ color: 'var(--text-muted)' }}>
              <th className="px-3 py-2 font-medium">Time spent (of your usual time)</th>
              <th className="px-3 py-2 font-medium text-right">Moves</th>
              <th className="px-3 py-2 font-medium text-right">Errors</th>
              <th className="px-3 py-2 font-medium text-right">Error rate</th>
              <th className="px-3 py-2 font-medium text-right">Share of your errors</th>
            </tr>
          </thead>
          <tbody>
            {data.buckets.map((b) => (
              <tr key={b.bucket} className="border-t" style={{ borderColor: 'var(--border)' }}>
                <td className="px-3 py-2" style={{ color: 'var(--text-primary)' }}>
                  <span className="font-mono whitespace-nowrap">{b.bucket}</span>
                  <span className="text-xs block sm:inline sm:ml-2" style={{ color: 'var(--text-muted)' }}>{b.label}</span>
                </td>
                <td className="px-3 py-2 text-right" style={{ color: 'var(--text-secondary)' }}>
                  {b.moves.toLocaleString()}
                </td>
                <td className="px-3 py-2 text-right" style={{ color: 'var(--text-secondary)' }}>
                  {b.errors.toLocaleString()}
                </td>
                <td className="px-3 py-2 text-right font-semibold text-indigo-400">{rate(b.error_rate)}</td>
                <td className="px-3 py-2 text-right" style={{ color: 'var(--text-secondary)' }}>
                  {share(b.share_of_errors)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {data.usual_times.length > 0 && (
        <p className="text-xs mb-4" style={{ color: 'var(--text-muted)' }}>
          Your usual time per move:{' '}
          {data.usual_times
            .map((u) => `${formatSpent(u.usual_ms)} in ${formatTimeControl(u.time_control)} (${plural(u.moves, 'move')})`)
            .join(', ')}
          .
        </p>
      )}
    </section>
  )
}

// The errors made quickly with plenty of clock left (a part of "Thinking
// time and errors", under the table, or under the chart and the table side
// by side from 2xl). Two columns of examples from 2xl.
function QuickErrors({ data }: { data: MoveTimes }) {
  const from = useFromHere()
  const quarter = Math.round(data.impulsive_max_ratio * 100)
  const plenty = Math.round(data.plenty_fraction * 100)
  return (
    <div className="2xl:mt-6">
      <h3 className="text-base font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>
        Quick errors with time to spare
      </h3>
      <p className="text-sm mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        {data.errors === 0
          ? 'No errors with a recorded time in this range.'
          : <>
              {data.impulsive_errors.toLocaleString()} of your {plural(data.errors, 'error')}
              {' '}({share(data.impulsive_share)}) took under {quarter}% of your usual time;{' '}
              {data.impulsive_with_plenty.toLocaleString()} of those with at least {plenty}% of your
              starting time still on the clock, so the clock gave no reason to hurry.
            </>}
      </p>
      {data.examples.length > 0 && (
        <div className="grid grid-cols-1 gap-1.5 2xl:grid-cols-2">
          {data.examples.map((ex) => (
            <ExampleCard
              key={`${ex.game_id}-${ex.ply}`}
              ex={ex}
              to={gameHref(ex.game_id, beforeMove(ex.ply))}
              from={from}
              title="Opens at the position before the move"
              extra={
                <>
                  Took {formatSpent(ex.time_spent_ms)} where your usual time in {formatTimeControl(ex.time_control)} is{' '}
                  {formatSpent(ex.usual_ms)} · {formatClock(ex.clock_before_ms)} on your clock before the move
                </>
              }
            />
          ))}
        </div>
      )}
    </div>
  )
}

function TimeOverTheGame({ data }: { data: MoveTimes }) {
  return (
    <section className="mt-10">
      <h2
        className="text-lg font-semibold mb-1 inline-flex items-center gap-1.5"
        style={{ color: 'var(--text-primary)' }}
      >
        Time over the game
        <InfoTip label="About time over the game">
          Per phase: your average time per move and your error rate (mistakes,
          blunders and misses per move). For the middlegame and the endgame
          also the clock you had at your first move in that phase, as a share
          of the starting time and in minutes, averaged over the games that
          reached it.
        </InfoTip>
      </h2>
      <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
        Where your clock goes in {data.time_class}.
      </p>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {data.phases.map((ph) => (
          <div
            key={ph.phase}
            className="rounded-lg p-4 border"
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
          >
            <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
              {PHASE_LABEL[ph.phase] ?? ph.phase}
            </p>
            <p className="text-2xl font-bold text-indigo-400">
              {ph.avg_spent_ms == null ? '–' : formatSpent(ph.avg_spent_ms)}
              <span className="text-xs font-normal ml-1" style={{ color: 'var(--text-muted)' }}>per move</span>
            </p>
            <p className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>
              Error rate {rate(ph.error_rate)} · {plural(ph.moves, 'move')}
            </p>
            {ph.phase !== 'opening' && (
              <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
                {ph.clock_at_start_fraction == null
                  ? 'Not reached in these games.'
                  : <>
                      Clock at the start: {share(ph.clock_at_start_fraction)} of the starting time
                      {ph.clock_at_start_ms != null && ` (about ${formatClock(ph.clock_at_start_ms)})`}
                      {ph.games_reached != null && `, over ${plural(ph.games_reached, 'game')}`}
                    </>}
              </p>
            )}
          </div>
        ))}
      </div>
    </section>
  )
}
