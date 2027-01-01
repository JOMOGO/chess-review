import { useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, ReferenceLine,
} from 'recharts'
import {
  getClockComparison,
  type ClockComparison as Comparison, type ClockComparisonData, type ClockedTimeClass,
  type ClockHistoryGame, type LongThinkExample, type TimeRange,
} from '../api/client'
import DisclosureArrow from '../components/DisclosureArrow'
import ExampleCard, { ExampleCardSkeleton } from '../components/ExampleCard'
import FilterGroup from '../components/FilterGroup'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import SegmentedControl from '../components/SegmentedControl'
import {
  ChartAreaSkeleton, LoadingRegion, Skeleton, SkeletonCard, SkeletonText,
} from '../components/Skeleton'
import {
  formatClock, formatDate, formatSpent, formatTimeControl, formatUserEval, parseTimestamp,
  plural, resultLabel,
} from '../lib/format'
import { beforeMove, gameHref, useFromHere } from '../lib/gameLinks'

// "Your clock and your opponents'" on the Time Pressure page: both sides of
// the same games beside each other, in one time control at a time (the rest
// of the page covers a whole tempo). The definitions are in the backend's
// analytics/clock_comparison.py. Descriptive only: a hard position gets a
// long think and an error alike, so nothing here says that one causes the
// other.
//
// The heading, the time control and the chart's move stay the same elements
// while the numbers load (the keyboard focus stays on them): every part
// takes `data` (null while loading) and switches its own inside.

const CHECKPOINTS = [10, 15, 20, 30]
const DEFAULT_CHECKPOINT = 15
// Below this many games the averages swing with a single one.
const FEW_GAMES = 20
const CONTROL_RE = /^\d{1,6}(\+\d{1,4})?$/

const CARD_STYLE = { background: 'var(--bg-card)', borderColor: 'var(--border)' }
const PRIMARY = { color: 'var(--text-primary)' }
const SECONDARY = { color: 'var(--text-secondary)' }
const MUTED = { color: 'var(--text-muted)' }
const FOCUS =
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]'

// Layout shared by the content and its placeholders.
const STAT_GRID = 'grid grid-cols-1 sm:grid-cols-3 gap-3 mb-6'
const STAT_CARD = 'rounded-lg border p-4 min-w-0'
// Two parts beside each other from 2xl, as in the rest of the page.
const PAIR_GRID = 'grid grid-cols-1 2xl:grid-cols-2 gap-x-6 gap-y-8 items-start mb-8'
const TABLE_BOX = 'scroll-x rounded-lg border'
const CELL = 'px-2 sm:px-3 py-2'
const CHART_HEIGHT = 'h-[240px] 2xl:h-[250px]'
const EXAMPLE_GRID = 'grid grid-cols-1 gap-1.5 2xl:grid-cols-2'

const YOU_COLOR = 'var(--chart-series-1)'
const OPPONENT_COLOR = 'var(--chart-series-2)'

const share = (x: number | null) => (x == null ? '–' : `${Math.round(x * 100)}%`)
const rate = (x: number | null) => (x == null ? '–' : `${(x * 100).toFixed(1)}%`)
const clock = (ms: number | null) => (ms == null ? '–' : formatClock(ms))
const spent = (ms: number | null) => (ms == null ? '–' : formatSpent(ms))

/** Your clock minus the opponent's, signed; from the whole seconds that are
 * shown, so the three numbers of a row agree. */
function clockDifference(you: number | null, opponent: number | null): string {
  if (you == null || opponent == null) return '–'
  const s = Math.floor(you / 1000) - Math.floor(opponent / 1000)
  return `${s > 0 ? '+' : s < 0 ? '−' : ''}${formatClock(Math.abs(s) * 1000)}`
}

export default function ClockComparison({
  playerId,
  timeClass,
  range,
}: {
  playerId: string
  /** null while the page does not know its tempo yet. */
  timeClass: ClockedTimeClass | null
  range: TimeRange
}) {
  const [params, setParams] = useSearchParams()
  const inUrl = params.get('control')
  const asked = inUrl && CONTROL_RE.test(inUrl) ? inUrl : null
  const moveInUrl = Number(params.get('clockMove'))
  const move = CHECKPOINTS.includes(moveInUrl) ? moveInUrl : DEFAULT_CHECKPOINT
  const setParam = (key: string, value: string) => {
    setParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set(key, value)
      return next
    }, { replace: true })
  }

  const query = useQuery({
    queryKey: ['clockComparison', playerId, timeClass, range, asked],
    queryFn: () => getClockComparison(playerId, timeClass!, range, asked),
    enabled: timeClass != null,
    // Another control of the same tempo and range: the list of controls
    // stays the same, so the menu stays in place while its numbers load.
    placeholderData: (previous, previousQuery) => {
      const key = previousQuery?.queryKey
      return key && key[1] === playerId && key[2] === timeClass && key[3] === range
        ? previous
        : undefined
    },
  })
  const loading = timeClass == null || query.isLoading || query.isPlaceholderData
  const answer: Comparison | null = query.data ?? null
  const controls = answer?.controls ?? []
  const shown = loading
    ? (controls.some((c) => c.time_control === asked) ? asked : answer?.time_control ?? null)
    : answer?.time_control ?? null

  let body: ReactNode
  if (query.isError) {
    body = (
      <QueryError
        message="Couldn't load the clock comparison."
        error={query.error}
        onRetry={() => query.refetch()}
      />
    )
  } else if (!loading && answer && answer.time_control == null) {
    body = (
      <p className="text-sm max-w-4xl" style={MUTED}>
        No {timeClass} games to compare in this range: a game counts once it
        is analysed, both sides made at least {answer.min_moves} moves and it
        has clock data.
        {answer.skipped.total > 0 && ` ${leftOutText(answer)}`}
      </p>
    )
  } else {
    const data = !loading && answer && answer.time_control != null ? answer : null
    body = (
      <>
        {data ? (
          <Summary data={data} timeClass={data.time_class} asked={asked} />
        ) : (
          <LoadingRegion label="Loading the clock comparison...">
            <SkeletonText className="text-sm w-full max-w-3xl" />
            <SkeletonText className="text-xs w-full max-w-md mt-1" />
            <div className={`${STAT_GRID} mt-4`}>
              {[0, 1, 2].map((i) => (
                <SkeletonCard key={i} className="p-4 min-w-0">
                  <SkeletonText className="text-sm w-40" />
                  <SkeletonText className="text-2xl font-bold w-28" />
                  <SkeletonText className="text-xs mt-1 w-44" />
                </SkeletonCard>
              ))}
            </div>
          </LoadingRegion>
        )}
        <div className={PAIR_GRID}>
          <Checkpoints data={data} />
          <OverTime data={data} move={move} onMove={(m) => setParam('clockMove', String(m))} />
        </div>
        <div className={PAIR_GRID}>
          <TimePerMove data={data} />
          <LongThinkFigures data={data} />
        </div>
        <LongThinkExamples data={data} />
      </>
    )
  }

  return (
    <section className="mb-12" aria-label="Your clock and your opponents'">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 mb-2">
        <h2
          className="text-lg font-semibold inline-flex items-center gap-1.5"
          style={PRIMARY}
        >
          Your clock and your opponents&apos;
          <InfoTip label="About the clock comparison" wide side="bottom">
            <Definitions />
          </InfoTip>
        </h2>
        {controls.length > 1 ? (
          <FilterGroup label="Time control" htmlFor="tp-control">
            <select
              id="tp-control"
              value={shown ?? ''}
              onChange={(e) => setParam('control', e.target.value)}
              className="px-2 py-1 text-xs rounded-md border"
              style={{ ...CARD_STYLE, ...PRIMARY }}
            >
              {controls.map((c) => (
                <option key={c.time_control} value={c.time_control}>
                  {formatTimeControl(c.time_control)} ({plural(c.games, 'game')})
                </option>
              ))}
            </select>
          </FilterGroup>
        ) : controls.length === 1 ? (
          <FilterGroup label="Time control">
            <span className="text-xs" style={PRIMARY}>
              {formatTimeControl(controls[0].time_control)} ({plural(controls[0].games, 'game')})
            </span>
          </FilterGroup>
        ) : loading && !query.isError ? (
          <FilterGroup label="Time control">
            <Skeleton className="w-28 h-[26px] rounded-md" />
          </FilterGroup>
        ) : null}
      </div>
      {body}
    </section>
  )
}

function Definitions() {
  return (
    <>
      <span className="block">
        Both sides of the same games, in one time control: analysed games in
        which each side made at least 5 moves. A clock is the reading right
        after a move, with its increment already added.
      </span>
      <span className="block mt-1">
        <strong>Even pace</strong> is the clock you would have if the starting
        time were spread evenly over 40 moves and every increment used as it
        comes.
      </span>
      <span className="block mt-1">
        <strong>At the end</strong> is each side&apos;s clock after its last
        move. In a game lost on time, the time that ran out after that move is
        not in it.
      </span>
      <span className="block mt-1">
        A <strong>long think</strong> is a move that took at least 10% of the
        starting time. <strong>Errors</strong> are mistakes, blunders and
        misses. A position is <strong>decided</strong> when one side is at
        least 5 pawns ahead in the evaluation.
      </span>
      <span className="block mt-1">
        This describes your games. Hard positions get long thinks and errors
        alike, so an error after a long think doesn&apos;t show that the
        thinking caused it.
      </span>
    </>
  )
}

function leftOutText({ skipped, min_moves }: Comparison): string {
  const reasons = [
    skipped.too_short > 0 && `${skipped.too_short} with fewer than ${min_moves} moves by a side`,
    skipped.no_clock > 0 && `${skipped.no_clock} without clock data`,
  ].filter(Boolean)
  return `${plural(skipped.total, 'analysed game')} left out: ${reasons.join(', ')}.`
}

// --- the scope line and the headline figures -----------------------------------------------

function Summary({
  data, timeClass, asked,
}: {
  data: ClockComparisonData
  timeClass: ClockedTimeClass
  asked: string | null
}) {
  const control = formatTimeControl(data.time_control)
  const { end, low_clock: low } = data
  const fallback = asked != null && data.chosen_by === 'default'
  return (
    <>
      <p className="text-sm max-w-4xl" style={SECONDARY}>
        {fallback && `No games in ${formatTimeControl(asked)} to compare here, so this shows ${control}. `}
        Only this part is about one time control: {plural(data.games, 'game')} in {control}. The
        parts below it cover all your {timeClass} games together.
      </p>
      {(data.skipped.total > 0 || data.games < FEW_GAMES) && (
        <p className="text-xs mt-1 max-w-4xl" style={MUTED}>
          {data.skipped.total > 0 && `${leftOutText(data)} `}
          {data.games < FEW_GAMES &&
            'These are few games: one game can still move the averages a lot.'}
        </p>
      )}
      <div className={`${STAT_GRID} mt-4`}>
        <Stat label="Less time than your opponent at the end">
          {end.user_behind} of {plural(end.games, 'game')}
        </Stat>
        <Stat
          label="Average clock at the end"
          sub={`Difference ${clockDifference(end.user_clock_ms, end.opponent_clock_ms)}`}
        >
          <Versus you={clock(end.user_clock_ms)} opponent={clock(end.opponent_clock_ms)} />
        </Stat>
        <Stat
          label={`Ever under ${formatClock(low.threshold_ms)}`}
          sub={`Number of games; ${formatClock(low.threshold_ms)} is 10% of the starting time`}
        >
          <Versus you={String(low.user_games)} opponent={String(low.opponent_games)} />
        </Stat>
      </div>
    </>
  )
}

function Stat({ label, sub, children }: { label: string; sub?: string; children: ReactNode }) {
  return (
    <div className={STAT_CARD} style={CARD_STYLE}>
      <p className="text-sm" style={SECONDARY}>{label}</p>
      <p className="text-2xl font-bold" style={PRIMARY}>{children}</p>
      {sub && <p className="text-xs mt-1" style={MUTED}>{sub}</p>}
    </div>
  )
}

/** "3:00 you · 5:00 opponents". */
function Versus({ you, opponent }: { you: string; opponent: string }) {
  const who = 'text-xs font-normal ml-1'
  return (
    <span className="flex flex-wrap gap-x-4">
      <span className="whitespace-nowrap">{you}<span className={who} style={MUTED}>you</span></span>
      <span className="whitespace-nowrap">
        {opponent}<span className={who} style={MUTED}>opponents</span>
      </span>
    </span>
  )
}

// --- tables --------------------------------------------------------------------------------

function Part({ title, text, children }: { title: string; text: ReactNode; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <h3 className="text-base font-semibold mb-1" style={PRIMARY}>{title}</h3>
      <div className="text-sm mb-3 max-w-4xl" style={SECONDARY}>{text}</div>
      {children}
    </div>
  )
}

/** A table of figures: the first column names the row, the rest are numbers. */
function FigureTable({
  caption, head, rows,
}: {
  caption: string
  head: string[]
  rows: { key: string; cells: ReactNode[] }[]
}) {
  return (
    <div className={TABLE_BOX} style={CARD_STYLE}>
      <table className="w-full text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="text-xs" style={MUTED}>
            {head.map((h, i) => (
              <th key={h} scope="col" className={`${CELL} font-medium ${i ? 'text-right' : 'text-left'}`}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody style={SECONDARY}>
          {rows.map(({ key, cells: [name, ...figures] }) => (
            <tr key={key} className="border-t" style={{ borderColor: 'var(--border)' }}>
              <th scope="row" className={`${CELL} text-left font-normal`} style={PRIMARY}>{name}</th>
              {figures.map((cell, i) => (
                <td key={i} className={`${CELL} text-right tabular-nums`}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** A figure table while it loads; the page's one announcement is above it. */
function FigureTableSkeleton({ rows, twoLines = false }: { rows: number; twoLines?: boolean }) {
  return (
    <div aria-hidden className="skeleton-region">
      <SkeletonCard>
        <div className={`${CELL} text-xs flex justify-between gap-6`}>
          <SkeletonText className="w-20" />
          <SkeletonText className="w-48" />
        </div>
        {Array.from({ length: rows }, (_, i) => (
          <div
            key={i}
            className={`${CELL} border-t text-sm flex justify-between gap-6`}
            style={{ borderColor: 'var(--border)' }}
          >
            <SkeletonText className="w-24" />
            <span className="w-56 max-w-full">
              <SkeletonText className="w-full" />
              {twoLines && <SkeletonText className="text-xs w-full" />}
            </span>
          </div>
        ))}
      </SkeletonCard>
    </div>
  )
}

const strong = (text: string) => <span className="font-semibold" style={PRIMARY}>{text}</span>

function Checkpoints({ data }: { data: ClockComparisonData | null }) {
  return (
    <Part
      title="Clock during the game"
      text={data
        ? <>
            Average clock after the same move of both sides. Later moves come
            from fewer, longer games. Even pace here is {formatSpent(data.pace.per_move_ms)} per
            move, which makes the starting time last {data.pace.moves} moves.
          </>
        : <>
            <SkeletonText className="w-full max-w-4xl" />
            <SkeletonText className="w-40" />
          </>}
    >
      {data ? (
        <FigureTable
          caption="Average clock of you and your opponents after a number of moves"
          head={['After move', 'You', 'Opponents', 'Difference', 'Even pace', 'Games you had less']}
          rows={data.checkpoints.map((c) => ({
            key: String(c.move),
            cells: [
              c.move,
              strong(clock(c.user_clock_ms)),
              clock(c.opponent_clock_ms),
              clockDifference(c.user_clock_ms, c.opponent_clock_ms),
              formatClock(c.even_pace_ms),
              <span key="games" className="whitespace-nowrap">
                {c.games ? `${c.user_behind} of ${c.games}` : 'No games'}
              </span>,
            ],
          }))}
        />
      ) : <FigureTableSkeleton rows={4} />}
    </Part>
  )
}

function TimePerMove({ data }: { data: ClockComparisonData | null }) {
  const t = data?.time_per_move
  return (
    <Part
      title="Time per move"
      text={t
        ? <>
            {spent(t.user.avg_spent_ms)} per move for you and {spent(t.opponent.avg_spent_ms)} for
            your opponents, with an error rate of {rate(t.user.error_rate)} for you
            and {rate(t.opponent.error_rate)} for them.
          </>
        : <SkeletonText className="text-sm w-full max-w-xl" />}
    >
      {t ? (
        <FigureTable
          caption="Average time per move of you and your opponents, per part of the game"
          head={['Moves', 'You', 'Opponents', 'Number of moves']}
          rows={t.blocks.map((b) => ({
            key: String(b.from_move),
            cells: [
              b.to_move == null ? `${b.from_move} and later` : `${b.from_move}–${b.to_move}`,
              <BlockTime key="you" time={strong(spent(b.user.avg_spent_ms))} part={b.user.share_of_time} whose="your" />,
              <BlockTime key="opponent" time={spent(b.opponent.avg_spent_ms)} part={b.opponent.share_of_time} whose="their" />,
              <>
                {b.user.moves.toLocaleString()} you
                <span className="block text-xs" style={MUTED}>
                  {b.opponent.moves.toLocaleString()} opponents
                </span>
              </>,
            ],
          }))}
        />
      ) : <FigureTableSkeleton rows={6} twoLines />}
    </Part>
  )
}

function BlockTime({ time, part, whose }: { time: ReactNode; part: number | null; whose: string }) {
  return (
    <>
      {time}
      <span className="block text-xs" style={MUTED}>{share(part)} of {whose} time</span>
    </>
  )
}

function LongThinkFigures({ data }: { data: ClockComparisonData | null }) {
  const l = data?.long_thinks
  return (
    <Part
      title="Long thinks"
      text={l
        ? `Moves that took ${formatClock(l.threshold_ms)} or longer, 10% of the starting time.`
        : <SkeletonText className="text-sm w-full max-w-md" />}
    >
      {l ? (
        <FigureTable
          caption="Long thinks of you and your opponents"
          head={['', 'You', 'Opponents']}
          rows={[
            { key: 'n', cells: ['Long thinks', strong(l.user.moves.toLocaleString()), l.opponent.moves.toLocaleString()] },
            { key: 'moves', cells: ['Share of all moves', share(l.user.share_of_moves), share(l.opponent.share_of_moves)] },
            { key: 'time', cells: ['Share of all time spent', share(l.user.share_of_time), share(l.opponent.share_of_time)] },
            { key: 'errors', cells: ['Ended in an error', l.user.errors, l.opponent.errors] },
            { key: 'decided', cells: ['Played in a decided position', l.user.decided, '–'] },
          ]}
        />
      ) : <FigureTableSkeleton rows={5} />}
    </Part>
  )
}

function LongThinkExamples({ data }: { data: ClockComparisonData | null }) {
  const from = useFromHere()
  if (!data) {
    return (
      <div aria-hidden className="skeleton-region">
        <SkeletonText className="text-sm w-full max-w-lg mb-2" />
        <div className={EXAMPLE_GRID}>
          {[0, 1, 2, 3].map((i) => <ExampleCardSkeleton key={i} extra />)}
        </div>
      </div>
    )
  }
  const { examples } = data.long_thinks
  if (examples.length === 0) return null
  return (
    <div>
      <h4 className="text-sm font-semibold mb-2" style={PRIMARY}>
        Your latest long thinks that ended in an error or came in a decided position
      </h4>
      <div className={EXAMPLE_GRID}>
        {examples.map((ex) => (
          <ExampleCard
            key={`${ex.game_id}-${ex.ply}`}
            ex={ex}
            to={gameHref(ex.game_id, beforeMove(ex.ply))}
            from={from}
            title="Opens at the position before the move"
            extra={
              <>
                {reasonText(ex)} · took {formatSpent(ex.time_spent_ms)} · {formatClock(ex.clock_before_ms)} on
                your clock before the move
              </>
            }
          />
        ))}
      </div>
    </div>
  )
}

function reasonText(ex: LongThinkExample): string {
  return ex.reason === 'error'
    ? 'Ended in an error'
    : `Position already decided (${formatUserEval(ex.user_eval_before)})`
}

// --- the chart over time -------------------------------------------------------------------

interface ChartPoint {
  i: number
  game: ClockHistoryGame
  date: string
  you: number
  opponent: number
}

/** The games in which both sides have a clock at `move`, oldest first. */
function chartPoints(data: ClockComparisonData, move: number): ChartPoint[] {
  const points: ChartPoint[] = []
  for (const game of data.history) {
    const c = game.clocks.find((x) => x.move === move)
    if (c?.user_clock_ms == null || c.opponent_clock_ms == null) continue
    points.push({
      i: points.length,
      game,
      date: game.played_at ? formatDate(parseTimestamp(game.played_at)) : '?',
      you: c.user_clock_ms,
      opponent: c.opponent_clock_ms,
    })
  }
  return points
}

function OverTime({
  data, move, onMove,
}: {
  data: ClockComparisonData | null
  move: number
  onMove: (move: number) => void
}) {
  const points = data ? chartPoints(data, move) : []
  return (
    <div className="min-w-0">
      <h3 className="text-base font-semibold mb-1" style={PRIMARY}>Game by game</h3>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 mb-3">
        <FilterGroup label="Clock after move">
          <SegmentedControl
            label="Clock after move"
            options={CHECKPOINTS.map((m) => ({ value: m, label: String(m) }))}
            value={move}
            onChange={onMove}
          />
        </FilterGroup>
      </div>
      {!data ? (
        <div aria-hidden className="skeleton-region">
          <SkeletonCard className="p-3">
            <ChartAreaSkeleton className={CHART_HEIGHT} />
            <SkeletonText className="text-xs w-64 mt-1" />
          </SkeletonCard>
          <SkeletonText className="text-xs w-full max-w-md mt-2" />
          <SkeletonText className="text-sm w-40 mt-1" />
        </div>
      ) : points.length === 0 ? (
        <p className="text-sm" style={MUTED}>
          In none of these games did both sides make move {move}.
        </p>
      ) : (
        <>
          <ClockChart data={data} move={move} points={points} />
          <ClockNumbers data={data} move={move} points={points} />
        </>
      )}
    </div>
  )
}

function ClockChart({
  data, move, points,
}: {
  data: ClockComparisonData
  move: number
  points: ChartPoint[]
}) {
  const start = data.starting_time_ms
  const highest = Math.max(start, ...points.flatMap((p) => [p.you, p.opponent]))
  const evenPace = data.checkpoints.find((c) => c.move === move)?.even_pace_ms
  // One label per day, at its first game.
  const ticks = points.filter((p, i) => i === 0 || p.date !== points[i - 1].date).map((p) => p.i)
  return (
    <div className="rounded-lg border p-3" style={CARD_STYLE}>
      <div
        role="img"
        aria-label={`Line chart of your clock and your opponent's after move ${move}, per game from the oldest to the newest. The numbers are in the table below.`}
        className={CHART_HEIGHT}
      >
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} margin={{ top: 8, right: 12, left: 0, bottom: 0 }} accessibilityLayer={false}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" vertical={false} />
            <XAxis
              dataKey="i"
              ticks={ticks}
              tickFormatter={(i: number) => points[i]?.date ?? ''}
              tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
              interval="preserveStartEnd"
              minTickGap={16}
              padding={{ left: 12, right: 12 }}
            />
            <YAxis
              width={44}
              domain={[0, highest]}
              ticks={[0, start / 4, start / 2, (3 * start) / 4, start]}
              tickFormatter={formatClock}
              tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
            />
            <Tooltip
              cursor={{ stroke: 'var(--chart-axis)' }}
              content={({ active, payload }) => {
                const p = active ? (payload?.[0]?.payload as ChartPoint | undefined) : undefined
                if (!p) return null
                return (
                  <div
                    className="text-xs rounded px-2 py-1.5"
                    style={{
                      background: 'var(--tooltip-bg)',
                      border: '1px solid var(--tooltip-border)',
                      color: 'var(--text-primary)',
                    }}
                  >
                    <p className="font-semibold">{p.date} · {resultLabel(p.game.user_result)}</p>
                    <p>You {formatClock(p.you)}</p>
                    <p>Opponent {formatClock(p.opponent)}</p>
                  </div>
                )
              }}
            />
            {evenPace != null && (
              <ReferenceLine y={evenPace} stroke="var(--text-secondary)" strokeDasharray="2 4" />
            )}
            <Line
              type="linear" dataKey="opponent" stroke={OPPONENT_COLOR} strokeWidth={2}
              strokeDasharray="6 3" dot={OpponentDot} activeDot={false} isAnimationActive={false}
            />
            <Line
              type="linear" dataKey="you" stroke={YOU_COLOR} strokeWidth={2}
              dot={{ r: 4, fill: YOU_COLOR, stroke: 'var(--bg-card)', strokeWidth: 1 }}
              activeDot={false} isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <p className="mt-1 text-xs flex flex-wrap gap-x-4 gap-y-1" style={SECONDARY}>
        <LegendItem mark={<circle cx="12" cy="6" r="4" fill={YOU_COLOR} />} stroke={YOU_COLOR}>
          You
        </LegendItem>
        <LegendItem
          mark={<rect x="8.5" y="2.5" width="7" height="7" fill={OPPONENT_COLOR} />}
          stroke={OPPONENT_COLOR} dash="6 3"
        >
          Opponent
        </LegendItem>
        <LegendItem stroke="var(--text-secondary)" dash="2 4">
          Even pace{evenPace != null && ` (${formatClock(evenPace)})`}
        </LegendItem>
      </p>
    </div>
  )
}

/** A square, so the two lines differ in more than their colour. */
function OpponentDot({ cx, cy, index }: { cx?: number; cy?: number; index?: number }) {
  if (cx == null || cy == null) return <g key={index} />
  return (
    <rect
      key={index} x={cx - 3.5} y={cy - 3.5} width={7} height={7}
      fill={OPPONENT_COLOR} stroke="var(--bg-card)" strokeWidth={1}
    />
  )
}

function LegendItem({
  mark, stroke, dash, children,
}: {
  mark?: ReactNode
  stroke: string
  dash?: string
  children: ReactNode
}) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <svg aria-hidden width="24" height="12">
        <line x1="0" y1="6" x2="24" y2="6" stroke={stroke} strokeWidth="2" strokeDasharray={dash} />
        {mark}
      </svg>
      {children}
    </span>
  )
}

/** The chart's numbers per game, and what the chart leaves out. */
function ClockNumbers({
  data, move, points,
}: {
  data: ClockComparisonData
  move: number
  points: ChartPoint[]
}) {
  const [open, setOpen] = useState(false)
  const from = useFromHere()
  const recent = data.history.length
  return (
    <>
      <p className="mt-2 text-xs max-w-4xl" style={MUTED}>
        One point per game, oldest on the left. Both sides made move {move} in {points.length} of{' '}
        {data.games > recent ? `the last ${recent} games` : `these ${plural(recent, 'game')}`}.
      </p>
      <details className="mt-1 text-sm" onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary
          className={`disclosure cursor-pointer select-none inline-flex items-center rounded ${FOCUS}`}
          style={SECONDARY}
        >
          <DisclosureArrow open={open} />
          The numbers per game
        </summary>
        <div className="mt-2">
          <FigureTable
            caption={`Your clock and your opponent's after move ${move}, per game, oldest first`}
            head={['Played', 'Result', 'You', 'Opponent', 'Difference']}
            rows={points.map((p) => ({
              key: p.game.game_id,
              cells: [
                <Link
                  key="game"
                  to={gameHref(p.game.game_id, 2 * move)}
                  state={{ from }}
                  className="whitespace-nowrap text-indigo-400 hover:text-indigo-300"
                >
                  {p.date}
                </Link>,
                resultLabel(p.game.user_result),
                strong(formatClock(p.you)),
                formatClock(p.opponent),
                clockDifference(p.you, p.opponent),
              ],
            }))}
          />
        </div>
      </details>
    </>
  )
}
