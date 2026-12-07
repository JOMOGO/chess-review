import { useEffect, useRef, useState, type ReactElement, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, Cell, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, ReferenceLine,
} from 'recharts'
import {
  getPracticeGroupProgress,
  type PracticeGroupPeriod, type PracticeGroupProgress, type PracticeGroupSide,
} from '../api/client'
import QueryError from '../components/QueryError'
import DisclosureArrow from '../components/DisclosureArrow'
import MotifName from '../components/MotifName'
import { ChartAreaSkeleton, LoadingRegion, SkeletonText } from '../components/Skeleton'
import { groupInSentence, groupTitle, type PracticeGroup } from '../lib/practiceGroups'
import { tint } from '../lib/palette'
import { formatAxisDate, formatDate, parseTimestamp, plural } from '../lib/format'
import { usePlayerProviders } from '../lib/usePlayerData'
import { providersName } from '../lib/provider'

// One practice group (a motif or a phase) over time, opened from the tally
// of "Your progress" on the Practice page (?progress=motif:fork). Two charts
// side by side from lg: the attempts per period in practice, and the rate
// of that error in your games per period with a mark where practice of the
// group began; then before against since the first attempt, and the
// numbers per period as a table (the charts' text alternative). The rules
// (periods, rates, the look-back, the floor) are in the backend's
// analytics/practice_trend.py. Descriptive only: never "practice caused
// this", and no direction when either side has too few games.

const FOCUS =
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]'
const CARD_STYLE = { background: 'var(--bg-card)', borderColor: 'var(--border)' }
const TOOLTIP_STYLE = {
  background: 'var(--tooltip-bg)',
  border: '1px solid var(--tooltip-border)',
  color: 'var(--text-primary)',
  fontSize: 12,
  padding: '6px 8px',
  borderRadius: 4,
}
const RIGHT_FILL = 'var(--chart-series-1)'
const OTHER_FILL = tint('var(--chart-series-1)', 35)
const RATE_FILL = 'var(--cls-mistake)'
const RATE_FILL_FEW = tint('var(--cls-mistake)', 40)
// A period with fewer games than this gets a lighter bar: its rate swings
// with a single game.
const FEW_GAMES = 5
const AXIS_TICK = { fill: 'var(--chart-axis)', fontSize: 11 }

const shareText = (x: number | null) => (x == null ? '–' : `${Math.round(x * 100)}%`)
const rateText = (x: number | null) => (x == null ? '–' : x.toFixed(1))

/** What the game-side rate counts, after the number ("per 100 endgame moves"). */
function perText(d: PracticeGroupProgress): string {
  return d.rate_of === 'moves' ? `per 100 ${d.key} moves` : 'per 100 games'
}

function periodLabel(start: string, unit: 'week' | 'month'): string {
  return formatAxisDate(parseTimestamp(start).getTime(), unit === 'week' ? 'day' : 'month')
}

// The two charts (in practice, in your games): side by side from lg.
const CHARTS_GRID = 'grid grid-cols-1 lg:grid-cols-2 gap-4'
const CHART_HEIGHT = 'h-[200px] sm:h-[220px] 2xl:h-[260px]'

function daysText(n: number): string {
  return n === 0 ? 'less than a day' : plural(n, 'day')
}

export default function PracticeOverTime({
  playerId,
  group,
  focusOnOpen,
  onClose,
}: {
  playerId: string
  group: PracticeGroup
  /** Move the focus to the heading when the group opens (not on a reload). */
  focusOnOpen: boolean
  onClose: () => void
}) {
  const query = useQuery({
    // Under ['practiceProgress', playerId], so a recorded attempt refreshes it.
    queryKey: ['practiceProgress', playerId, group.kind, group.key],
    queryFn: () => getPracticeGroupProgress(playerId, group.kind, group.key),
  })
  const headingRef = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    if (focusOnOpen) headingRef.current?.focus()
  }, [focusOnOpen, group.kind, group.key])

  const title = group.kind === 'motif'
    ? <><MotifName motif={group.key} /> over time</>
    : <>{groupTitle(group)} over time</>
  const d = query.data

  return (
    <section
      id="practice-over-time"
      aria-labelledby="practice-over-time-title"
      className="mt-6 rounded-lg border p-4 text-sm"
      style={CARD_STYLE}
    >
      <div className="flex items-start justify-between gap-3 mb-2">
        <h2
          id="practice-over-time-title"
          ref={headingRef}
          tabIndex={-1}
          // Focused when the group opens (not a tab stop): no ring.
          className="text-lg font-semibold outline-none"
          style={{ color: 'var(--text-primary)' }}
        >
          {title}
        </h2>
        <button
          type="button"
          onClick={onClose}
          className={`shrink-0 px-3 py-1 rounded border text-sm hover:border-indigo-500 ${FOCUS}`}
          style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }}
        >
          Close
        </button>
      </div>

      {query.isLoading ? (
        <LoadingRegion label="Loading..." className="space-y-4">
          <SkeletonText className="w-full max-w-2xl" />
          <div className={CHARTS_GRID}>
            {[0, 1].map((i) => (
              <div key={i} className="min-w-0 rounded-lg border p-3" style={{ borderColor: 'var(--border)' }}>
                <SkeletonText className="font-semibold w-28" />
                <SkeletonText className="text-xs w-full max-w-sm mb-2" />
                <ChartAreaSkeleton className={CHART_HEIGHT} />
                <SkeletonText className="text-xs w-48 mt-1" />
              </div>
            ))}
          </div>
        </LoadingRegion>
      ) : query.isError ? (
        <QueryError compact message="Couldn't load this over time." error={query.error} onRetry={() => query.refetch()} />
      ) : d && !d.practised ? (
        <p style={{ color: 'var(--text-secondary)' }}>
          You haven&apos;t practised {groupInSentence(group)} yet.
        </p>
      ) : d ? (
        <GroupView playerId={playerId} group={group} d={d} />
      ) : null}
    </section>
  )
}

function GroupView({ playerId, group, d }: { playerId: string; group: PracticeGroup; d: PracticeGroupProgress }) {
  const providers = usePlayerProviders(playerId)
  const unit = d.unit ?? 'week'
  const c = d.comparison
  const firstLabel = d.first_period ? periodLabel(d.first_period, unit) : null
  const data = d.periods.map((p) => ({
    ...p,
    label: periodLabel(p.start, unit),
    other: p.attempts - p.correct,
  }))
  const per = perText(d)
  // The charts stop at a number of months; the before side can start earlier.
  const chartCut = !!c && data.length > 0 &&
    parseTimestamp(data[0].start).getTime() > parseTimestamp(c.before.start).getTime()

  return (
    <div className="space-y-4">
      {d.first_attempt_at && (
        <p className="max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
          You first practised {groupInSentence(group)} on {formatDate(d.first_attempt_at)}:{' '}
          {plural(d.practice.attempts, 'attempt')} on {plural(d.practice.positions, 'position')} so far,{' '}
          {shareText(d.practice.share)} right with the first move.
        </p>
      )}

      <div className={CHARTS_GRID}>
        <ChartCard
          title="In practice"
          caption={`Attempts per ${unit}. The lower part of a bar was right with the first move.`}
          legend={
            <>
              <Swatch color={RIGHT_FILL}>Right with the first move</Swatch>
              <Swatch color={OTHER_FILL}>Other attempts</Swatch>
            </>
          }
          label={`Bar chart of your attempts at ${groupInSentence(group)} per ${unit}. The numbers are in the table below.`}
        >
          <BarChart data={data} margin={{ top: 8, right: 4, left: 0, bottom: 0 }} accessibilityLayer={false}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" vertical={false} />
            <XAxis dataKey="label" tick={AXIS_TICK} minTickGap={16} interval="preserveStartEnd" />
            <YAxis allowDecimals={false} width={32} tick={AXIS_TICK} />
            <Tooltip
              cursor={{ fill: 'var(--bg-hover)' }}
              content={({ active, payload }) => {
                const p = active ? (payload?.[0]?.payload as (PracticeGroupPeriod & { label: string }) | undefined) : undefined
                if (!p) return null
                return (
                  <div style={TOOLTIP_STYLE}>
                    <p className="font-semibold">{unit === 'week' ? 'Week of ' : ''}{p.label}</p>
                    <p>{p.attempts === 0 ? 'No attempts' : `${plural(p.attempts, 'attempt')}, ${p.correct} right with the first move (${shareText(p.share)})`}</p>
                  </div>
                )
              }}
            />
            <Bar dataKey="correct" stackId="a" fill={RIGHT_FILL} stroke="var(--bg-card)" strokeWidth={1} />
            <Bar dataKey="other" stackId="a" fill={OTHER_FILL} stroke="var(--bg-card)" strokeWidth={1} radius={[3, 3, 0, 0]} />
          </BarChart>
        </ChartCard>

        <ChartCard
          title="In your games"
          caption={
            d.rate_of === 'moves'
              ? `Your mistakes, blunders and misses in the ${d.key} per 100 of your ${d.key} moves, per ${unit}.`
              : `Your mistakes, blunders and misses with ${groupInSentence(group)} per 100 games, per ${unit}.`
          }
          legend={
            <>
              {firstLabel && (
                <span className="inline-flex items-center gap-1.5">
                  <span aria-hidden className="inline-block w-0 h-3 border-l-2 border-dashed" style={{ borderColor: 'var(--text-secondary)' }} />
                  Started: the {unit} of your first attempt
                </span>
              )}
              <Swatch color={RATE_FILL_FEW}>Fewer than {FEW_GAMES} games</Swatch>
            </>
          }
          label={`Bar chart of your errors with ${groupInSentence(group)} ${per} in your games, per ${unit}, with a line at the ${unit} you started practising. The numbers are in the table below.`}
        >
          <BarChart data={data} margin={{ top: 18, right: 4, left: 0, bottom: 0 }} accessibilityLayer={false}>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" vertical={false} />
            <XAxis dataKey="label" tick={AXIS_TICK} minTickGap={16} interval="preserveStartEnd" />
            <YAxis width={32} tick={AXIS_TICK} />
            <Tooltip
              cursor={{ fill: 'var(--bg-hover)' }}
              content={({ active, payload }) => {
                const p = active ? (payload?.[0]?.payload as (PracticeGroupPeriod & { label: string }) | undefined) : undefined
                if (!p) return null
                return (
                  <div style={TOOLTIP_STYLE}>
                    <p className="font-semibold">{unit === 'week' ? 'Week of ' : ''}{p.label}</p>
                    <p>{gamesText(d, p)}</p>
                  </div>
                )
              }}
            />
            {firstLabel && (
              <ReferenceLine
                x={firstLabel}
                stroke="var(--text-secondary)"
                strokeDasharray="4 3"
                label={{ value: 'Started', position: 'top', fill: 'var(--text-secondary)', fontSize: 11 }}
              />
            )}
            <Bar dataKey="rate" fill={RATE_FILL} radius={[3, 3, 0, 0]}>
              {data.map((p) => (
                <Cell key={p.start} fill={p.games < FEW_GAMES ? RATE_FILL_FEW : RATE_FILL} />
              ))}
            </Bar>
          </BarChart>
        </ChartCard>
      </div>

      {c && (
        <div className="max-w-4xl space-y-2">
          <h3 className="font-semibold" style={{ color: 'var(--text-primary)' }}>
            Before and since you started
          </h3>
          <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5">
            <dt style={{ color: 'var(--text-muted)' }}>Before</dt>
            <dd style={{ color: 'var(--text-secondary)' }}>
              <SideText d={d} side={c.before} />
              <span className="block text-xs" style={{ color: 'var(--text-muted)' }}>
                Games played {formatDate(c.before.start)} – {formatDate(c.before.end)}: the {daysText(c.lookback_days)} before your first attempt
                {c.from_first_game
                  ? ', from your first analysed game'
                  : c.since_days < c.min_lookback_days ? ` (at least ${c.min_lookback_days} days)` : ' (as many days as since)'}.
              </span>
            </dd>
            <dt style={{ color: 'var(--text-muted)' }}>Since</dt>
            <dd style={{ color: 'var(--text-secondary)' }}>
              <SideText d={d} side={c.since} />
              <span className="block text-xs" style={{ color: 'var(--text-muted)' }}>
                Games played from {formatDate(c.since.start)} until today ({daysText(c.since_days)}).
              </span>
            </dd>
          </dl>
          <Verdict d={d} />
        </div>
      )}

      <div className="max-w-4xl space-y-1 text-xs" style={{ color: 'var(--text-muted)' }}>
        <p>
          Descriptive, not a significance test. Your games change for many reasons (opponents,
          tempo, form, what else you study), so a change here doesn&apos;t show that practice caused it.
        </p>
        {d.rate_of === 'games' && (
          <p>
            The analysis only marks a motif on your own mistakes, blunders and misses, not on the
            chances you had and took, so the rate is per game played.
          </p>
        )}
        <p>
          Attempts include positions you had seen before, so the share also rises from remembering
          them. On days without the engine only the stored best move counted as right.
        </p>
        <p>
          All your analysed games{providers && providers.length > 1 ? ` from ${providersName(providers)}` : ''} and
          all your attempts count, in every tempo: the range and tempo filters don&apos;t apply here. A game counts on the
          side of the moment it was played (a daily game: when it ended), also one you were playing when you
          started. Periods are calendar {unit === 'week' ? 'weeks, Monday first' : 'months'}.
          {firstLabel && ` The ${unit} marked Started holds games from both sides.`}
          {chartCut && ` The charts show the last ${plural(d.periods.length, unit)}; the before side reaches further back.`}
        </p>
      </div>

      <NumbersTable d={d} unit={unit} />
    </div>
  )
}

function gamesText(d: PracticeGroupProgress, p: { games: number; moves: number | null; errors: number; rate: number | null }): string {
  if (p.games === 0) return 'No analysed games'
  const counts = d.rate_of === 'moves'
    ? `${plural(p.errors, 'error')} in ${plural(p.moves ?? 0, `${d.key} move`)}, ${plural(p.games, 'game')}`
    : `${plural(p.errors, 'error')} in ${plural(p.games, 'game')}`
  return p.rate == null ? `${counts}: no rate` : `${rateText(p.rate)} ${perText(d)} (${counts})`
}

function SideText({ d, side }: { d: PracticeGroupProgress; side: PracticeGroupSide }) {
  if (side.games === 0) return <span>No analysed games.</span>
  return (
    <span>
      {side.rate == null ? '–' : <b style={{ color: 'var(--text-primary)' }}>{rateText(side.rate)}</b>}{' '}
      {perText(d)}:{' '}
      {d.rate_of === 'moves'
        ? `${plural(side.errors, 'error')} in ${plural(side.moves ?? 0, `${d.key} move`)}, ${plural(side.games, 'game')}.`
        : `${plural(side.errors, 'error')} in ${plural(side.games, 'game')}.`}
    </span>
  )
}

const DIRECTION_GLYPH = { lower: '↓', higher: '↑', same: '→' } as const

function Verdict({ d }: { d: PracticeGroupProgress }) {
  const c = d.comparison
  if (!c) return null
  const min = d.min_games
  if (!c.enough) {
    const fewSince = c.since.games < min
    const fewBefore = c.before.games < min
    const text = fewSince && fewBefore
      ? `Too few games to compare: ${c.before.games} before and ${c.since.games} since you started practising this (at least ${min} on each side).`
      : fewSince
        ? `Too few games since you started practising this to compare: ${c.since.games} (at least ${min} on each side).`
        : `Too few games before you started practising this to compare: ${c.before.games} (at least ${min} on each side).`
    return <p style={{ color: 'var(--text-secondary)' }}>{text}</p>
  }
  const dir = c.direction ?? 'same'
  const numbers = `${rateText(c.since.rate)} since against ${rateText(c.before.rate)} before, ${perText(d)}`
  const words = {
    lower: `Lower since you started practising: ${numbers}.`,
    higher: `Higher since you started practising: ${numbers}.`,
    same: `About the same since you started practising (within ${Math.round(c.same_within * 100)}%): ${numbers}.`,
  }[dir]
  return (
    <p style={{ color: 'var(--text-primary)' }}>
      <span aria-hidden className="font-bold mr-1.5">{DIRECTION_GLYPH[dir]}</span>
      {words}
    </p>
  )
}

function ChartCard({
  title, caption, legend, label, children,
}: {
  title: string
  caption: string
  legend: ReactNode
  /** What the chart shows, for a screen reader (the table has the numbers). */
  label: string
  children: ReactElement
}) {
  return (
    <div className="min-w-0 rounded-lg border p-3" style={{ borderColor: 'var(--border)' }}>
      <h3 className="font-semibold" style={{ color: 'var(--text-primary)' }}>{title}</h3>
      <p className="text-xs mb-2" style={{ color: 'var(--text-secondary)' }}>{caption}</p>
      <div role="img" aria-label={label} className={CHART_HEIGHT}>
        <ResponsiveContainer width="100%" height="100%">
          {children}
        </ResponsiveContainer>
      </div>
      {legend && (
        <p className="mt-1 text-xs flex flex-wrap gap-x-4 gap-y-1" style={{ color: 'var(--text-secondary)' }}>
          {legend}
        </p>
      )}
    </div>
  )
}

function Swatch({ color, children }: { color: string; children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span aria-hidden className="inline-block w-3 h-3 rounded-sm" style={{ background: color }} />
      {children}
    </span>
  )
}

/** The numbers of both charts per period: their text alternative. Periods
 * with neither games nor attempts are left out. */
function NumbersTable({ d, unit }: { d: PracticeGroupProgress; unit: 'week' | 'month' }) {
  const [open, setOpen] = useState(false)
  const rows = d.periods.filter((p) => p.games > 0 || p.attempts > 0)
  const phase = d.rate_of === 'moves'
  const cell = 'px-2 py-1 whitespace-nowrap'
  const th = `${cell} font-medium text-right`
  const td = `${cell} text-right tabular-nums`
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className={`disclosure cursor-pointer select-none inline-flex items-center rounded ${FOCUS}`} style={{ color: 'var(--text-secondary)' }}>
        <DisclosureArrow open={open} />
        The numbers per {unit}
      </summary>
      <div className="scroll-x mt-2">
        <table className="text-xs">
          <caption className="sr-only">
            Per {unit}: attempts in practice and your errors in your games.
          </caption>
          <thead style={{ color: 'var(--text-muted)' }}>
            <tr>
              <th scope="col" className={`${cell} font-medium text-left`}>{unit === 'week' ? 'Week of' : 'Month'}</th>
              <th scope="col" className={th}>Attempts</th>
              <th scope="col" className={th}>Right at once</th>
              <th scope="col" className={th}>Games</th>
              {phase && <th scope="col" className={th}>{groupTitle({ kind: 'phase', key: d.key })} moves</th>}
              <th scope="col" className={th}>Errors</th>
              <th scope="col" className={th}>{phase ? 'Per 100 moves' : 'Per 100 games'}</th>
            </tr>
          </thead>
          <tbody style={{ color: 'var(--text-secondary)' }}>
            {rows.map((p) => (
              <tr key={p.start} className="border-t" style={{ borderColor: 'var(--border)' }}>
                <th scope="row" className={`${cell} text-left font-normal tabular-nums`}>
                  {periodLabel(p.start, unit)}
                  {p.start === d.first_period && <span style={{ color: 'var(--text-muted)' }}> (started)</span>}
                </th>
                <td className={td}>{p.attempts}</td>
                <td className={td}>{p.attempts ? `${p.correct} (${shareText(p.share)})` : '–'}</td>
                <td className={td}>{p.games}</td>
                {phase && <td className={td}>{p.moves ?? 0}</td>}
                <td className={td}>{p.games ? p.errors : '–'}</td>
                <td className={td}>{rateText(p.rate)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-1 text-xs" style={{ color: 'var(--text-muted)' }}>
        {unit === 'week' ? 'Weeks' : 'Months'} without games or attempts are left out.
      </p>
    </details>
  )
}
