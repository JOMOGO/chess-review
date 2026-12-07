import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  getPhasePerformance, getPhaseExamples,
  type PhasePerformance, type PhaseExample, type TimeRange,
} from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import ExampleCard, { ExampleCardSkeleton } from '../components/ExampleCard'
import { LoadingRegion, SkeletonCard, SkeletonText } from '../components/Skeleton'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { CPL_EXPLANATION } from '../lib/explanations'
import { beforeMove, gameHref, practiceHref } from '../lib/gameLinks'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { usePageWidth } from '../lib/pageWidth'

const PHASE_DESCRIPTIONS: Record<string, string> = {
  opening:
    'First 20 plies with most pieces still on the board. Mostly book/principle moves; high CPL here usually means you are out of book or guessing.',
  middlegame:
    'Pieces developed, plans formed. Most decisions made here. High CPL = tactical or strategic gaps.',
  endgame:
    'Few pieces left. Technique matters most: king activity, opposition, pawn breaks, conversion. High CPL here often points to weak technique.',
}

const PHASE_LABEL: Record<string, string> = {
  opening: 'Opening',
  middlegame: 'Middlegame',
  endgame: 'Endgame',
}

// Minimum opponent moves before we trust the delta. Below this the comparison
// is noisy (one game with a wild opponent skews the average).
const DELTA_MIN_SAMPLE = 30

// Cap examples per column so the three side-by-side lists stay readable on a
// laptop viewport. 12 is enough to spot a pattern; the GameReview deep-link
// gets users into the full game when they want more.
const EXAMPLES_PER_PHASE = 12

function deltaColor(delta: number): string {
  // Positive delta = user CPL > opponent CPL = relatively weaker. Red.
  // Negative delta = user CPL < opponent CPL = relatively stronger. Green.
  if (delta > 10) return '#ef4444'
  if (delta > 3) return '#f97316'
  if (delta < -10) return '#22c55e'
  if (delta < -3) return '#84cc16'
  return 'var(--text-secondary)'
}

export default function PhaseDashboard() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // Three columns of worst moves: on a wide screen each gets more room.
  usePageWidth('wide')

  const query = useQuery({
    queryKey: ['phasePerformance', id, range, timeClass],
    queryFn: () => getPhasePerformance(id!, range, timeClass),
    enabled: !!id,
  })

  // The page's top, also while its data loads.
  const header = (
    <>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Phase Performance
      </h1>
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        How you perform in the opening, middlegame, and endgame &mdash; and how
        you stack up against the opponents you face there.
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
    return (
      <div>
        {header}
        <LoadingRegion label="Loading..." className={PHASE_GRID}>
          {['opening', 'middlegame', 'endgame'].map((p) => <PhaseColumnSkeleton key={p} />)}
        </LoadingRegion>
      </div>
    )
  }
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />

  const data = query.data ?? []

  return (
    <div>
      {header}

      {data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No analyzed games in this range and tempo. Pick a wider range or
          another tempo.
        </AnalysisEmpty>
      ) : (
        <div className={PHASE_GRID}>
          {data.map((d) => (
            <PhaseColumn
              key={d.phase}
              row={d}
              playerId={id!}
              range={range}
            />
          ))}
        </div>
      )}
    </div>
  )
}

// One phase per row below lg (at 768 three columns were too narrow for a
// move and its opening); three side by side from lg.
const PHASE_GRID = 'grid grid-cols-1 lg:grid-cols-3 gap-3 items-start'
const PHASE_CARD = 'rounded-lg border p-4 flex flex-col gap-3'
// Two columns of moves when the phase has a full row to itself (a container
// query: one column inside the three-column layout).
const WORST_MOVES_GRID = 'grid grid-cols-1 gap-1.5 @2xl:grid-cols-2'
// Placeholder rows for the worst moves while they load (of EXAMPLES_PER_PHASE).
const WORST_MOVES_PLACEHOLDERS = 8

function WorstMovesSkeleton() {
  return (
    <LoadingRegion label="Loading..." className={WORST_MOVES_GRID}>
      {Array.from({ length: WORST_MOVES_PLACEHOLDERS }, (_, i) => (
        <ExampleCardSkeleton key={i} variant="compact" />
      ))}
    </LoadingRegion>
  )
}

/** A phase's card while the page loads: title, the three figures, the error
 * rates and the worst moves. */
function PhaseColumnSkeleton() {
  return (
    <SkeletonCard className={PHASE_CARD}>
      <div className="flex items-center gap-1.5">
        <SkeletonText className="text-lg w-28" />
        <SkeletonText className="text-xs w-16 ml-auto" />
      </div>
      <div className="flex items-baseline gap-4">
        {[0, 1, 2].map((i) => (
          <div key={i} className="flex flex-col">
            <SkeletonText className="text-[10px] w-8" />
            <SkeletonText className="text-lg leading-tight w-14" />
          </div>
        ))}
      </div>
      <SkeletonText className="text-xs w-56" />
      <div className="@container border-t pt-3" style={{ borderColor: 'var(--border)' }}>
        <div className="flex items-center justify-between mb-2">
          <SkeletonText className="text-xs w-20" />
          <SkeletonText className="text-xs w-24" />
        </div>
        <div className={WORST_MOVES_GRID}>
          {Array.from({ length: WORST_MOVES_PLACEHOLDERS }, (_, i) => (
            <ExampleCardSkeleton key={i} variant="compact" />
          ))}
        </div>
      </div>
    </SkeletonCard>
  )
}

function PhaseColumn({
  row, playerId, range,
}: {
  row: PhasePerformance
  playerId: string
  range: TimeRange
}) {
  const [timeClass] = useTimeClass()
  const examplesQuery = useQuery({
    queryKey: ['phaseExamples', playerId, row.phase, range, timeClass],
    queryFn: () => getPhaseExamples(playerId, row.phase, EXAMPLES_PER_PHASE, range, timeClass),
    enabled: !!playerId,
  })

  const delta = row.avg_cpl - row.opponent_avg_cpl
  const trustDelta = row.opponent_sample_size >= DELTA_MIN_SAMPLE
  const examples: PhaseExample[] = examplesQuery.data ?? []

  return (
    <div
      className={PHASE_CARD}
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      {/* Phase title */}
      <div className="flex items-center gap-1.5">
        <span
          className="text-lg font-semibold capitalize"
          style={{ color: 'var(--text-primary)' }}
        >
          {PHASE_LABEL[row.phase] ?? row.phase}
        </span>
        <InfoTip label={`What is the ${row.phase}?`}>
          {PHASE_DESCRIPTIONS[row.phase] ??
            'A segment of the game classified by move number and remaining material.'}
        </InfoTip>
        <span className="ml-auto text-xs" style={{ color: 'var(--text-muted)' }}>
          {row.sample_size} moves
        </span>
      </div>

      {/* You / Opp / Δ row */}
      <div className="flex items-baseline gap-4">
        <Metric label="You" value={row.avg_cpl.toFixed(1)} suffix="cpl" color="#818cf8" />
        <Metric label="Opp" value={row.opponent_avg_cpl.toFixed(1)} suffix="cpl" />
        <Metric
          label="Δ"
          value={`${delta > 0 ? '+' : ''}${delta.toFixed(1)}`}
          color={trustDelta ? deltaColor(delta) : 'var(--text-muted)'}
          tip={
            trustDelta
              ? delta > 0
                ? 'You play this phase WORSE than your opponents on average — relative weakness.'
                : delta < 0
                  ? 'You play this phase BETTER than your opponents on average — relative strength.'
                  : 'You match your opponents in this phase.'
              : `Too few opponent moves (${row.opponent_sample_size}) to trust the comparison — need ≥ ${DELTA_MIN_SAMPLE}.`
          }
        />
      </div>

      {/* Error rates */}
      <div className="flex items-center gap-3 text-xs flex-wrap" style={{ color: 'var(--text-secondary)' }}>
        <ErrorRate label="Blunder" value={row.blunder_rate} color="var(--cls-blunder)" />
        <ErrorRate label="Mistake" value={row.mistake_rate} color="var(--cls-mistake)" />
        <ErrorRate label="Inacc" value={row.inaccuracy_rate} color="var(--cls-inaccuracy)" />
      </div>

      {/* Worst moves — always-visible. Each item is a two-line compact card
          so several fit per column without horizontal overflow. */}
      <div className="@container border-t pt-3" style={{ borderColor: 'var(--border)' }}>
        <div className="flex items-center justify-between mb-2">
          <span className="text-xs uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
            Worst moves
          </span>
          <Link
            to={practiceHref(playerId, { phase: row.phase })}
            className="text-xs text-indigo-400 hover:text-indigo-300"
            title={`Practise the positions where you went wrong in the ${row.phase}`}
          >
            Practice these →
          </Link>
        </div>
        {examplesQuery.isLoading ? (
          <WorstMovesSkeleton />
        ) : examplesQuery.isError ? (
          <QueryError
            compact
            message="Could not load the worst moves."
            error={examplesQuery.error}
            onRetry={() => examplesQuery.refetch()}
          />
        ) : examples.length === 0 ? (
          <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
            No mistakes worse than inaccuracy in this range.
          </p>
        ) : (
          <div className={WORST_MOVES_GRID}>
            {examples.map((ex) => (
              <ExampleCard
                key={ex.move_id}
                ex={ex}
                variant="compact"
                to={gameHref(ex.game_id, beforeMove(ex.ply))}
                from={`/players/${playerId}/phases`}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

function Metric({
  label, value, suffix, color, tip,
}: {
  label: string
  value: string
  suffix?: string
  color?: string
  tip?: string
}) {
  return (
    <div className="flex flex-col">
      <span className="text-[10px] uppercase tracking-wide inline-flex items-center gap-1"
        style={{ color: 'var(--text-muted)' }}>
        {label}
        {tip && <InfoTip label={label}>{tip}</InfoTip>}
      </span>
      <span className="text-lg font-bold leading-tight" style={{ color: color ?? 'var(--text-primary)' }}>
        {value}
        {suffix && <span className="text-xs font-normal ml-1" style={{ color: 'var(--text-muted)' }}>{suffix}</span>}
      </span>
    </div>
  )
}

function ErrorRate({ label, value, color }: { label: string; value: number; color: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span className="w-1.5 h-1.5 rounded-full" style={{ background: color }} aria-hidden />
      <span>{label} {(value * 100).toFixed(1)}%</span>
    </span>
  )
}
