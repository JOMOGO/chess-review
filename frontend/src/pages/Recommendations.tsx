import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  getRecommendations,
  type Recommendation,
  type RecommendationAction,
  type RecommendationKind,
  type TentativeEvidence,
  type TimeClassFilter,
  type TimeRange,
} from '../api/client'
import BackButton from '../components/BackButton'
import RecommendationEvidence from '../components/RecommendationEvidence'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import DisclosureArrow from '../components/DisclosureArrow'
import { LoadingRegion, Skeleton, SkeletonCard, SkeletonText } from '../components/Skeleton'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { withScope } from '../lib/gameLinks'
import { kindColor, tint } from '../lib/palette'
import { useMotifHostTip } from '../lib/useMotifHostTip'

const KIND_LABELS: Record<RecommendationKind, string> = {
  opening_leak: 'Opening',
  phase_weakness: 'Phase',
  phase_vs_peer: 'Phase vs peer',
  time_pressure: 'Time',
  rating_wall: 'Rating',
  color_asymmetry: 'Color',
  missed_wins: 'Conversion',
  endgame_pattern: 'Endgame type',
  anti_repertoire: 'Unprepared',
  tactic_blindspot: 'Missed tactics',
  blunder_pattern: 'Blunder kind',
  time_of_day: 'Time of day',
  tilt: 'Tilt',
  time_losses: 'Lost on time',
}

// Kind colours: lib/palette.ts (kindColor), values per theme in index.css.

// A kind from a newer backend that this page doesn't know yet still renders.
const kindLabel = (kind: string) =>
  KIND_LABELS[kind as RecommendationKind] ?? kind.replace(/_/g, ' ')

const TREND_GLYPH: Record<'improving' | 'worsening' | 'stable', string> = {
  improving: '↓',
  worsening: '↑',
  stable: '·',
}

const TREND_COLOR: Record<'improving' | 'worsening' | 'stable', string> = {
  improving: 'var(--success)',
  worsening: 'var(--text-danger)',
  stable: 'var(--text-muted)',
}

export default function Recommendations() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  const [expanded, setExpanded] = useState<string | null>(null)

  const query = useQuery({
    queryKey: ['recommendations', id, range, timeClass],
    queryFn: () => getRecommendations(id!, range, timeClass),
    enabled: !!id,
  })

  // The page's top, also while the recommendations are computed.
  const header = (
    <>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        What should you train?
      </h1>
      <p className="mb-3" style={{ color: 'var(--text-secondary)' }}>
        Your weaknesses ranked by how much they hurt you. Each item shows the
        numbers it's based on so you can decide if it's worth working on.
      </p>

      <div className="filter-row mb-5">
        <RangeTempoFilters
          range={range}
          onRangeChange={setRange}
          timeClass={timeClass}
          onTimeClassChange={setTimeClass}
        />
        <span className="ml-auto text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          How is this scored?
          <InfoTip>
            Each weakness gets a 0-1 priority blending <strong>severity</strong>{' '}
            (how much worse than your own baseline) and <strong>volume</strong>{' '}
            (how often it hits you). All thresholds are relative to your own
            CPL, so the advice scales to your level.
          </InfoTip>
        </span>
      </div>
    </>
  )

  if (query.isError)
    return (
      <QueryError
        message="Couldn't load recommendations."
        error={query.error}
        onRetry={() => query.refetch()}
      />
    )

  // No data yet while the recommendations are computed. One render for both:
  // the header, the filters and the explanation of how it works are the same
  // elements before and after (an opened explanation stays open, a focused
  // filter keeps the focus); the baseline and the list have placeholders.
  const data = query.data
  const recs = data?.recommendations ?? []
  const tentative = data?.tentative ?? []
  const baseline = data?.baseline

  return (
    <div>
      {header}

      {!baseline ? (
        <LoadingRegion label="Computing…">
          <SkeletonCard className={BASELINE_CARD}>
            {[0, 1, 2, 3].map((i) => (
              <div key={i}>
                <SkeletonText className="text-xs w-24" />
                <SkeletonText className="text-xl font-bold w-14" />
              </div>
            ))}
          </SkeletonCard>
        </LoadingRegion>
      ) : (
      <div
        className={`${BASELINE_CARD} border`}
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      >
        <BaselineStat label="Games" value={baseline.games} />
        <BaselineStat label="Baseline accuracy" value={`${baseline.accuracy}%`} />
        {/* Averaged over all your moves, so long games weigh more; the
            dashboard's "Avg CPL" averages the per-game values instead. */}
        <BaselineStat label="Baseline CPL per move" value={baseline.avg_cpl.toFixed(1)} />
        <BaselineStat
          label="Blunder rate"
          value={`${(baseline.blunder_rate * 100).toFixed(1)}%`}
        />
      </div>
      )}

      {baseline && (baseline.games === 0 ? (
        // Nothing to rank: say why (nothing imported/analysed yet, or just
        // nothing in this range/tempo) instead of "nothing broken".
        <div className="mb-4">
          <AnalysisEmpty playerId={id!}>
            No analyzed games in this range and tempo, so there is nothing to
            rank yet. Pick a wider range or another tempo.
          </AnalysisEmpty>
        </div>
      ) : data?.message && (
        <p className="mb-4" style={{ color: 'var(--text-muted)' }}>{data.message}</p>
      ))}

      <Catalogue />

      {!baseline ? (
        <div aria-hidden className="skeleton-region space-y-2">
          {[0, 1, 2, 3, 4].map((i) => <RecommendationCardSkeleton key={i} />)}
        </div>
      ) : recs.length === 0 && baseline.games === 0 ? null : recs.length === 0 ? (
        <div
          className="rounded-lg p-6 border text-center"
          style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
        >
          {tentative.length > 0 ? (
            <>
              <p className="text-lg" style={{ color: 'var(--text-primary)' }}>
                No weakness is clear enough yet to be sure of.
              </p>
              <p className="text-sm mt-1" style={{ color: 'var(--text-secondary)' }}>
                There are possible patterns below, but each still rests on too
                few games to tell a real weakness from chance. More games (or a
                wider range) will confirm or dismiss them.
              </p>
            </>
          ) : (
            <>
              <p className="text-lg" style={{ color: 'var(--text-primary)' }}>
                Nothing obviously broken in this range.
              </p>
              <p className="text-sm mt-1" style={{ color: 'var(--text-secondary)' }}>
                Either your stats are tight or there aren't enough games yet to spot a
                pattern. Try widening the range.
              </p>
            </>
          )}
        </div>
      ) : (
        <div className="space-y-2">
          {recs.every((r) => r.descriptive) && tentative.length > 0 && (
            // Only the description of your missed tactics is listed: say
            // plainly that no tested weakness cleared the bar.
            <p className="text-sm mb-2" style={{ color: 'var(--text-secondary)' }}>
              No weakness is clear enough yet to be sure of. Below is a
              description of your missed tactics, followed by possible patterns
              that still rest on too few games to tell a real weakness from
              chance.
            </p>
          )}
          {recs.map((r, i) => (
            <RecommendationCard
              key={r.id}
              rec={r}
              rank={i + 1}
              isOpen={expanded === r.id}
              onToggle={() => setExpanded(expanded === r.id ? null : r.id)}
            />
          ))}
        </div>
      )}

      {tentative.length > 0 && (
        <section className="mt-8">
          <h2 className="text-lg font-semibold mb-1" style={{ color: 'var(--text-secondary)' }}>
            Possible patterns
          </h2>
          <p className="text-sm mb-3" style={{ color: 'var(--text-muted)' }}>
            These look like weaknesses, but they rest on too few games to be
            sure yet: they could still be chance. Each one says how far it is
            from the bar a recommendation has to clear.
          </p>
          <div className="space-y-2">
            {tentative.map((r) => (
              <RecommendationCard
                key={r.id}
                rec={r}
                tentative
                isOpen={expanded === r.id}
                onToggle={() => setExpanded(expanded === r.id ? null : r.id)}
              />
            ))}
          </div>
        </section>
      )}
    </div>
  )
}

const BASELINE_CARD = 'rounded-lg p-4 mb-6 grid grid-cols-2 md:grid-cols-4 gap-4'

/** A recommendation's (closed) card while they are computed: the rank, the
 * kind and title, the summary and the priority. */
function RecommendationCardSkeleton() {
  return (
    <SkeletonCard className="p-3 flex gap-x-3 items-start">
      <Skeleton className="size-7 rounded-full mt-0.5 shrink-0" />
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2">
          <Skeleton className="h-[19px] w-16 shrink-0" />
          <SkeletonText className="w-72" />
        </div>
        <SkeletonText className="text-sm mt-1 w-full max-w-2xl" />
      </div>
      <div className="hidden sm:flex flex-col items-end self-center min-w-[60px]">
        <SkeletonText className="text-xs w-12" />
        <SkeletonText className="text-sm w-6" />
      </div>
      <span className="w-5 shrink-0" />
    </SkeletonCard>
  )
}

function RecommendationCard({
  rec: r,
  rank,
  tentative = false,
  isOpen,
  onToggle,
}: {
  rec: Recommendation
  rank?: number
  tentative?: boolean
  isOpen: boolean
  onToggle: () => void
}) {
  // Tentative items reuse the card but read quieter: dashed border, muted
  // badge, no rank and no trend chip.
  const color = kindColor(r.kind)
  // A missed-tactic item names its motif in the title (backend text, inside
  // the toggle button): hovering the title or keyboard focus on the button
  // explains the motif, without a control inside the button.
  const { hostProps, zoneProps, anchorRef, nodes } = useMotifHostTip(
    r.kind === 'tactic_blindspot' ? [r.evidence.motif] : [],
  )
  return (
    <div
      className={`rounded-lg border ${tentative ? 'border-dashed' : ''}`}
      style={{
        background: 'var(--bg-card)',
        borderColor: 'var(--border)',
        opacity: tentative ? 0.85 : undefined,
      }}
    >
      {/* A grid so the priority can move: below sm it sits on one line
          under the title (the summary gets the full width), from sm in its
          own column on the right. */}
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={isOpen}
        className="w-full p-3 text-left grid grid-cols-[auto_minmax(0,1fr)_auto] sm:grid-cols-[auto_minmax(0,1fr)_auto_auto] gap-x-3 items-start"
        {...hostProps}
      >
        <span
          className="col-start-1 row-[1/span_3] sm:row-[1/span_2] mt-0.5 w-7 h-7 flex items-center justify-center rounded-full font-bold text-xs flex-shrink-0"
          style={
            tentative
              ? { border: '1px dashed var(--border)', color: 'var(--text-muted)' }
              : { background: tint(color, 13), color }
          }
        >
          {tentative ? '?' : rank}
        </span>
        <div className="col-start-2 row-start-1 min-w-0 flex items-center gap-2 flex-wrap">
          <span
            className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded"
            style={
              tentative
                ? { background: 'var(--bg-hover)', color: 'var(--text-muted)' }
                : { background: tint(color, 13), color }
            }
          >
            {kindLabel(r.kind)}
          </span>
          <span
            ref={anchorRef}
            className={`min-w-0 ${tentative ? 'font-medium' : 'font-semibold'}`}
            style={{ color: tentative ? 'var(--text-secondary)' : 'var(--text-primary)' }}
            {...zoneProps}
          >
            {r.title}
          </span>
        </div>
        <p
          className="col-start-2 row-start-3 sm:row-start-2 text-sm mt-1"
          style={{ color: 'var(--text-secondary)' }}
        >
          {r.summary}
        </p>
        <div
          className="col-start-2 row-start-2 mt-1 flex items-baseline gap-2
                     sm:col-start-3 sm:row-[1/span_2] sm:mt-0 sm:self-center
                     sm:flex-col sm:items-end sm:gap-1"
        >
          {tentative ? <BarDistance rec={r} /> : <ScoreBar score={r.score} />}
          {!tentative && r.trend && <TrendChip trend={r.trend} />}
        </div>
        <span
          className="col-start-3 row-[1/span_3] sm:col-start-4 sm:row-[1/span_2] w-5 text-center self-center"
          style={{ color: 'var(--text-muted)' }}
          aria-hidden
        >
          {isOpen ? '▴' : '▾'}
        </span>
        {nodes}
      </button>
      {isOpen && <RecommendationDetail rec={r} />}
    </div>
  )
}

/** For a tentative item: its evidence against the bar it missed. */
function BarDistance({ rec }: { rec: Recommendation }) {
  const t = (rec.evidence as { tentative?: TentativeEvidence } | undefined)?.tentative
  if (!t) return null
  const tooFew = t.sample < t.sample_needed
  return (
    <div
      className="flex items-baseline gap-1.5 sm:flex-col sm:items-end sm:gap-0 sm:self-center sm:min-w-[60px]"
      title={
        `p = ${t.p_value} (needed ${t.p_needed}); z = ${t.z} (needed ${t.z_needed}); ` +
        `${t.sample} ${t.sample_unit} (${t.sample_needed} needed for a firm conclusion)`
      }
    >
      <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
        {/* First word of the unit: "games", "opportunities", ... */}
        {tooFew ? t.sample_unit.split(' ')[0] || 'games' : 'z / needed'}
      </span>
      <span className="text-sm font-bold" style={{ color: 'var(--text-secondary)' }}>
        {tooFew ? `${t.sample}/${t.sample_needed}` : `${t.z.toFixed(1)}/${t.z_needed.toFixed(1)}`}
      </span>
    </div>
  )
}

function TrendChip({ trend }: { trend: NonNullable<Recommendation['trend']> }) {
  const tone = TREND_COLOR[trend.direction]
  const glyph = TREND_GLYPH[trend.direction]
  const deltaText =
    trend.direction === 'stable'
      ? 'stable'
      : `${trend.delta >= 0 ? '+' : ''}${(trend.delta * 100).toFixed(0)}`
  const tooltip =
    trend.note
      ?? `Severity now ${(trend.current * 100).toFixed(0)} vs ${(trend.prior * 100).toFixed(0)} prior.`
  return (
    <span
      title={tooltip}
      className="text-[10px] font-bold inline-flex items-center gap-0.5"
      style={{ color: tone }}
    >
      {glyph} {deltaText}
    </span>
  )
}

type CatalogueEntry = {
  title: string
  what: string
  when_triggered: string
  evidence: string
  actions: string
}

// Keyed by kind: a kind without an entry does not compile.
const CATALOGUE: Record<RecommendationKind, CatalogueEntry> = {
  opening_leak: {
    title: 'Opening leak',
    what:
      'An opening (split by color) where you score clearly worse, or play clearly less accurately, than you do overall.',
    when_triggered:
      'At least 5 games in the opening, and either your score in it (a draw counts as half) is at least 10 points below your overall score, or your CPL in it is at least 1.4× your overall CPL (CPL only judged from 10 games) — in both cases demonstrably: even the most favourable plausible value is still worse than your overall level. Because many openings are checked at once, the bar is raised so that at most about 1 in 20 flagged openings is a fluke.',
    evidence:
      'Opening name, ECO code, color, games, W/D/L, your score in it with its plausible range, your overall score, opening CPL and your overall CPL, and which of the two triggered it.',
    actions:
      'Review your games in that opening (the game list filtered to the opening and color, in the current range and tempo); open the line on the Lichess Opening Browser.',
  },
  phase_weakness: {
    title: 'Phase weakness',
    what:
      'A game phase (opening, middlegame, endgame) where your accuracy is clearly worse than in your other phases.',
    when_triggered:
      'Average CPL in that phase is at least 1.25× your CPL in the other phases, both sides have at least 10 games, and the gap is too large to be chance (with the bar raised for checking three phases).',
    evidence:
      'Phase, your moves and games in it, its CPL, your CPL in the other phases, the ratio, how many standard errors the gap is, blunder/mistake/inaccuracy rate.',
    actions:
      'Open the Phase Performance page; jump to Lichess puzzles tagged with that phase theme (opening / middlegame / endgame).',
  },
  phase_vs_peer: {
    title: 'Phase vs peer',
    what:
      'A phase where the opponents you actually face play clearly better than you do in the same games — catches relative weaknesses that phase_weakness misses (your CPL looks fine for you, but lags the player pool you face).',
    when_triggered:
      'At least 50 opponent moves and 10 games in that phase, your CPL is at least 1.15× your opponents\', and the gap is too large to be chance (with the bar raised for checking three phases).',
    evidence:
      'Phase, your CPL, opponent CPL, the difference and how many standard errors it is, move and game counts.',
    actions:
      'Open Phase Performance (which now shows the You/Opp/Δ breakdown); solve Lichess puzzles tagged with that phase theme.',
  },
  time_pressure: {
    title: 'Time-pressure cliff',
    what:
      'Your accuracy drops sharply once your clock runs low in a given time class (bullet, blitz, rapid or classical; daily games have no running clock).',
    when_triggered:
      'Moves are bucketed by the share of the starting time left (more than half, 25-50%, 10-25%, 5-10%, under 5%), so the buckets mean the same in every time control. Per time class, only buckets with at least 30 moves from 10 games take part. A bucket is flagged when its CPL is at least 1.5× the CPL in the calmest of those buckets and the difference is too large to be chance (with the bar raised for the number of buckets checked).',
    evidence:
      'Time class, the flagged bucket and the calm reference bucket (moves, games, CPL, blunder rate), the ratio and how many standard errors the gap is.',
    actions:
      'Open the Time Pressure page for that time class; try a slower time control; practise on a clock (Puzzle Storm link).',
  },
  rating_wall: {
    title: 'Rating wall',
    what:
      'An opponent rating bucket where you score demonstrably below what your rating and theirs predict — either because you blunder against that strength, or because you get out-prepared. Losing more often to stronger players is expected and is not a wall.',
    when_triggered:
      'At least 10 rated games against the bucket, and your score (a draw counts as half) is at least 5 points below the score the ratings predict, with even the most favourable plausible value still below it. The bar is raised for the number of buckets checked.',
    evidence:
      'Bucket, games, W/D/L, your points against the points the ratings predict, your score with its plausible range, average ratings, CPL in the bucket vs your baseline, and a mode: "blunder-driven" (your CPL is high) or "out-prepared / positional" (your CPL is fine, so something else is losing).',
    actions:
      'Review your losses against that rating range (the filtered game list); blunder-driven: tactics puzzles, out-prepared: study your opening repertoire; open the bracket on the Performance by Rating page.',
  },
  color_asymmetry: {
    title: 'Color asymmetry',
    what:
      'A clear gap between how you score with white versus black — almost always means one repertoire is weaker than the other. A small edge for white is normal.',
    when_triggered:
      'At least 10 games with each color, a score gap of at least 10 points (score = wins + half the draws), and a gap too large to be chance.',
    evidence:
      'Weaker color, full breakdown for each color (games, W/D/L, score rate, win rate, CPL), the gap and how many standard errors it is.',
    actions:
      'Strengthen the weaker repertoire (Lichess studies link); review your games with the weaker color (the filtered game list).',
  },
  missed_wins: {
    title: 'Missed wins',
    what:
      'Games where your evaluation reached a winning advantage but you didn\'t convert. Strong signal that the win-conversion stage is leaking points.',
    when_triggered:
      'You held ≥ +2.0 eval for at least 4 consecutive plies in at least 5 games, and you won demonstrably less than 60% of those games (even the most favourable plausible conversion rate is below 60%). Games without a result are left out.',
    evidence:
      'How many games reached a winning eval, how many you converted, drew, lost, the conversion rate with its plausible range, and up to three games you did not win, each opening at the move where the win slipped away.',
    actions:
      'Drill endgame puzzles; open the Phase Performance page to inspect endgame CPL specifically.',
  },
  endgame_pattern: {
    title: 'Endgame type weakness',
    what:
      'A specific endgame (rook + pawns vs rook, K + P vs K, etc.) where you score clearly worse from a winning position than in your won endgames overall — much more actionable than "your endgame is bad" because it points at a concrete technique to study.',
    when_triggered:
      'You reached that endgame with a winning eval in at least 5 games, and your score from there (a draw counts as half) is at least 10 points below your score across all won endgames, demonstrably so. The bar is raised for the number of endgame types checked.',
    evidence:
      'Endgame, games reached, wins and draws, your score there with its plausible range, your score across all won endgames, games where you didn\'t win, average eval at entry.',
    actions:
      'Review the games that reached it (the filtered game list); open the Endgames page on that endgame, where each game opens at the moment it was won; solve Lichess endgame puzzles.',
  },
  anti_repertoire: {
    title: 'Unprepared line',
    what:
      'An opening you have met only 3 or 4 times but score very badly in. With so few games only an extreme result is evidence, so this rarely shows up — a couple of losses in a rare line is not yet a repertoire hole.',
    when_triggered:
      '3 or 4 games in the line (below the opening-leak minimum), and your score in it is at least 10 points below your overall score with even the most favourable plausible value still below it. The bar is raised for the number of lines checked. Skipped if the line is already flagged as a full opening leak.',
    evidence:
      'Opening name, ECO, color, games, W/D/L, your score with its plausible range, your overall score, opening CPL.',
    actions:
      'Open the Lichess Opening Browser for the line; review the few games you have (the filtered game list).',
  },
  tactic_blindspot: {
    title: 'Most-missed tactic',
    what:
      'Which tactical motif (fork, pin, skewer, …) you miss. It comes in two forms. The comparison: when an opponent\'s error left a tactic on the board, how often you punished it, per motif of the engine\'s punishing line, against how often you punished the other errors your opponents made. A motif you clearly find less often than the rest is a real blind spot. Without such a motif it stays a description: which motif shows up most among the tactics you missed. That description is not a comparison (there is no reliable figure for how often players at your level miss each motif), so it does not claim you miss it more than others, and it is ranked only on how many of your games it touches.',
    when_triggered:
      'Comparison: a motif with at least 20 opportunities (opponent errors whose punishing line has it; 10 for a possible pattern) where your punish rate is at least 15 points below your punish rate in your other opportunities, and the gap is too large to be chance. The bar is raised for the number of motifs checked. Description: the most common motif among your missed-tactic moves appears in at least 10 of them; a move is counted once even when it carries several motifs.',
    evidence:
      'Comparison: how many of the opponent errors that left the motif on the board you punished, that rate with its plausible range, your rate in the other opportunities, and up to three games where you missed it, each opening at the position you faced. Description: motif, number of missed-tactic moves with it, games affected, its share of all your missed-tactic moves, average cp loss, and the count for every motif.',
    actions:
      'Solve Lichess puzzles tagged with the motif (when there\'s a matching theme); open the Tactical Patterns page on that motif (for the comparison: its section on punishing your opponents\' errors); review the games where you missed it (the filtered game list).',
  },
  blunder_pattern: {
    title: 'Blunder pattern (hung pieces)',
    what:
      'Tells you what *kind* of blunder you make. If most of your blunders simply leave a piece the opponent can win, you need basic-safety training, not deep tactics.',
    when_triggered:
      'At least 20 of your blunders analysed, and demonstrably more than 40% of them left a piece en prise: after your move the opponent can capture a piece of yours and come out at least about the exchange ahead (an undefended piece, or a defended one attacked by something cheaper), counting what your move itself captured.',
    evidence:
      'Blunders examined, hung-piece count, percentage with its plausible range, games affected, and three example games that open at the blunder.',
    actions:
      'Solve Lichess "hanging piece" puzzles; build the habit of asking what each move attacks/defends before playing it.',
  },
  time_of_day: {
    title: 'Time-of-day weakness',
    what:
      'You play clearly worse during certain hours. Often correlates with fatigue or late-night sessions.',
    when_triggered:
      'A 3-hour block in your local time (summer time taken into account per game) with at least 10 games, where your CPL is at least 1.3× your CPL at other hours and the gap is too large to be chance (with the bar raised for the number of blocks checked). Daily games are left out.',
    evidence:
      'The block, its games and CPL, your CPL at other hours, the ratio and how many standard errors the gap is.',
    actions:
      'Save serious chess for your strong hours; play casually outside them.',
  },
  tilt: {
    title: 'Tilt (post-loss drop)',
    what:
      'Within a single session, the game you play right after a loss is clearly less accurate than the game after a win or a draw. Suggests emotional control, not chess skill, is the bottleneck.',
    when_triggered:
      'At least 10 games right after a loss and 10 right after a win or draw, all within a session (games less than 60 minutes apart), post-loss accuracy at least 3 points lower, and a gap too large to be chance. Games after a game without a result, and daily games, are left out.',
    evidence:
      'Average accuracy after a loss vs after a win or draw, sample sizes, the gap and how many standard errors it is.',
    actions:
      'Hard rule: stop playing after 2 consecutive losses; open Accuracy Trend to see the dip in context.',
  },
  time_losses: {
    title: 'Losing on time',
    what:
      'Of the games that were decided on time, you lose clearly more than your opponents do. It compares your losses on time with your opponents\' losses on time in the same games (bullet, blitz, rapid and classical games that were analysed; daily games have no running clock), so it is about your clock handling, not about how often games end on time in your tempo.',
    when_triggered:
      'At least 10 games decided on time (6 for a possible pattern), you lost at least 60% of them, and a sign test against an even split (50%) shows the share is too large to be chance: even the most favourable plausible share is still above 50%.',
    evidence:
      'Games decided on time, your losses and wins on time, your share of the losses with its plausible range against 50%, and how many of those losses came in a position that was not lost when the flag fell (eval after the last move above -2.0), with up to three of those games, each opening at the final position.',
    actions:
      'Open the Game Endings page (lost on time, with the outlook at the flag); review your losses on time (the filtered game list); keep a time reserve.',
  },
}

const CATALOGUE_KINDS = Object.entries(CATALOGUE) as [RecommendationKind, CatalogueEntry][]

function Catalogue() {
  const [open, setOpen] = useState(false)
  return (
    <details
      open={open}
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      className="rounded-lg border mb-4"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <summary
        className="disclosure px-4 py-2 text-sm font-medium"
        style={{ color: 'var(--text-primary)' }}
      >
        <DisclosureArrow open={open} />
        How does this work?
      </summary>
      <div className="p-4 border-t" style={{ borderColor: 'var(--border)' }}>
        <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
          Every recommendation is one of the {CATALOGUE_KINDS.length} kinds below. Most compare a
          group of your games or moves with a reference from your own play
          (your overall score, your other phases, your calm clock, what the
          ratings predict, your opponents in the same games) and only show up
          when the gap is both large enough to matter and too large to be
          chance. Three use a fixed reference instead (missed wins: 60%
          converted; hung pieces: 40% of blunders; losses on time: an even
          split with your opponents), and the most-missed tactic compares
          the motifs you punish when your opponents allow them, or, when no
          motif stands out, is a description without any comparison. Each shows the
          evidence behind it and proposes one or more concrete training
          actions. Priority is{' '}
          <strong>0.65·severity + 0.35·volume</strong>:
          <em> severity</em> measures how big the gap is, on one scale for
          every kind (0 for the description of your missed tactics);{' '}
          <em>volume</em> is the share of your games or moves it concerns.
        </p>
        <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
          Below the recommendations, <strong>possible patterns</strong> are
          gaps that are large enough to matter but not yet clear enough to
          rule out chance (too few games, or just under the bar). They are
          listed closest-to-the-bar first, never get a trend arrow, and each
          says what it is missing. Gaps that are well within chance are not
          shown at all.
        </p>
        <div className="space-y-3">
          {CATALOGUE_KINDS.map(([kind, c]) => (
            <div
              key={kind}
              className="rounded p-3 border"
              style={{ background: 'var(--bg-hover)', borderColor: 'var(--border)' }}
            >
              <div className="flex items-center gap-2 mb-1 flex-wrap">
                <span
                  className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded shrink-0"
                  style={{
                    background: tint(kindColor(kind), 13),
                    color: kindColor(kind),
                  }}
                >
                  {KIND_LABELS[kind]}
                </span>
                <span className="font-semibold min-w-0" style={{ color: 'var(--text-primary)' }}>
                  {c.title}
                </span>
              </div>
              <dl className="text-xs grid grid-cols-1 md:grid-cols-[110px_minmax(0,1fr)] gap-x-3 gap-y-1">
                <dt style={{ color: 'var(--text-muted)' }}>What it means</dt>
                <dd style={{ color: 'var(--text-secondary)' }}>{c.what}</dd>
                <dt style={{ color: 'var(--text-muted)' }}>Triggered when</dt>
                <dd style={{ color: 'var(--text-secondary)' }}>{c.when_triggered}</dd>
                <dt style={{ color: 'var(--text-muted)' }}>Evidence shown</dt>
                <dd style={{ color: 'var(--text-secondary)' }}>{c.evidence}</dd>
                <dt style={{ color: 'var(--text-muted)' }}>Suggested actions</dt>
                <dd style={{ color: 'var(--text-secondary)' }}>{c.actions}</dd>
              </dl>
            </div>
          ))}
        </div>
      </div>
    </details>
  )
}

function BaselineStat({ label, value }: { label: string; value: string | number }) {
  return (
    <div>
      <p className="text-xs" style={{ color: 'var(--text-secondary)' }}>{label}</p>
      <p className="text-xl font-bold text-indigo-400">{value}</p>
    </div>
  )
}

function ScoreBar({ score }: { score: number }) {
  const pct = Math.round(score * 100)
  const color = pct >= 70 ? 'var(--text-danger)' : pct >= 40 ? 'var(--warning)' : 'var(--success)'
  return (
    <div className="flex items-baseline gap-1.5 sm:flex-col sm:items-end sm:gap-0 sm:self-center sm:min-w-[60px]">
      <span className="text-xs" style={{ color: 'var(--text-muted)' }}>priority</span>
      <span className="text-sm font-bold" style={{ color }}>{pct}</span>
    </div>
  )
}

function RecommendationDetail({ rec }: { rec: Recommendation }) {
  const [range] = useTimeRange()
  const [timeClass] = useTimeClass()
  return (
    <div className="px-3 pb-3 border-t pt-3" style={{ borderColor: 'var(--border)' }}>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div>
          <p className="text-xs uppercase tracking-wide mb-1" style={{ color: 'var(--text-muted)' }}>
            Why this matters
          </p>
          <div className="text-xs space-y-0.5" style={{ color: 'var(--text-secondary)' }}>
            <p>Severity: {(rec.severity * 100).toFixed(0)}/100</p>
            <p>Volume: {(rec.volume * 100).toFixed(0)}/100</p>
            <p>Priority: {(rec.score * 100).toFixed(0)}/100</p>
          </div>
          <p className="text-xs uppercase tracking-wide mt-3 mb-1" style={{ color: 'var(--text-muted)' }}>
            Evidence
          </p>
          <RecommendationEvidence rec={rec} />
        </div>
        <div>
          <p className="text-xs uppercase tracking-wide mb-2" style={{ color: 'var(--text-muted)' }}>
            Suggested actions
          </p>
          <div className="space-y-1.5">
            {rec.actions.map((a, i) => (
              <ActionLink key={i} action={a} range={range} timeClass={timeClass} />
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

function ActionLink({
  action,
  range,
  timeClass,
}: {
  action: RecommendationAction
  range: TimeRange
  timeClass: TimeClassFilter
}) {
  const className =
    'block rounded px-3 py-2 text-sm border transition-colors hover:border-indigo-500'
  const style = {
    background: 'var(--bg-card)',
    borderColor: 'var(--border)',
    color: 'var(--text-primary)',
  }
  const labelWithExt = action.external ? `${action.label} ↗` : action.label

  if (!action.href) {
    return (
      <div className={className} style={{ ...style, opacity: 0.7 }}>
        {action.label}
      </div>
    )
  }
  if (action.external) {
    return (
      <a
        className={className}
        style={style}
        href={action.href}
        target="_blank"
        rel="noreferrer noopener"
      >
        {labelWithExt}
      </a>
    )
  }
  return (
    <Link className={className} style={style} to={withScope(action.href, range, timeClass)}>
      {action.label}
    </Link>
  )
}
