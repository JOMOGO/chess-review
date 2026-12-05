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
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { withScope } from '../lib/gameLinks'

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
}

const KIND_COLORS: Record<RecommendationKind, string> = {
  opening_leak: '#a78bfa',
  phase_weakness: '#fb923c',
  phase_vs_peer: '#818cf8',
  time_pressure: '#f87171',
  rating_wall: '#facc15',
  color_asymmetry: '#34d399',
  missed_wins: '#60a5fa',
  endgame_pattern: '#a3e635',
  anti_repertoire: '#c084fc',
  tactic_blindspot: '#5eead4',
  blunder_pattern: '#f43f5e',
  time_of_day: '#22d3ee',
  tilt: '#fb7185',
}

// A kind from a newer backend that this page doesn't know yet still renders.
const kindLabel = (kind: string) =>
  KIND_LABELS[kind as RecommendationKind] ?? kind.replace(/_/g, ' ')
const kindColor = (kind: string) => KIND_COLORS[kind as RecommendationKind] ?? '#94a3b8'

const TREND_GLYPH: Record<'improving' | 'worsening' | 'stable', string> = {
  improving: '↓',
  worsening: '↑',
  stable: '·',
}

const TREND_COLOR: Record<'improving' | 'worsening' | 'stable', string> = {
  improving: '#10b981',
  worsening: '#ef4444',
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

  if (query.isLoading) return <p style={{ color: 'var(--text-secondary)' }}>Computing…</p>
  if (query.isError)
    return (
      <QueryError
        message="Couldn't load recommendations."
        error={query.error}
        onRetry={() => query.refetch()}
      />
    )

  const data = query.data!
  const recs = data.recommendations
  const tentative = data.tentative ?? []
  const baseline = data.baseline

  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        What should you train?
      </h1>
      <p className="mb-3" style={{ color: 'var(--text-secondary)' }}>
        Your weaknesses ranked by how much they hurt you. Each item shows the
        numbers it's based on so you can decide if it's worth working on.
      </p>

      <div className="flex items-center gap-3 mb-5 flex-wrap">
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

      <div
        className="rounded-lg p-4 mb-6 border grid grid-cols-2 md:grid-cols-4 gap-4"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      >
        <BaselineStat label="Games" value={baseline.games} />
        <BaselineStat label="Baseline accuracy" value={`${baseline.accuracy}%`} />
        <BaselineStat label="Baseline CPL" value={baseline.avg_cpl.toFixed(1)} />
        <BaselineStat
          label="Blunder rate"
          value={`${(baseline.blunder_rate * 100).toFixed(1)}%`}
        />
      </div>

      {baseline.games === 0 ? (
        // Nothing to rank: say why (nothing imported/analysed yet, or just
        // nothing in this range/tempo) instead of "nothing broken".
        <div className="mb-4">
          <AnalysisEmpty playerId={id!}>
            No analyzed games in this range and tempo, so there is nothing to
            rank yet. Pick a wider range or another tempo.
          </AnalysisEmpty>
        </div>
      ) : data.message && (
        <p className="mb-4" style={{ color: 'var(--text-muted)' }}>{data.message}</p>
      )}

      <Catalogue />

      {recs.length === 0 && baseline.games === 0 ? null : recs.length === 0 ? (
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
  return (
    <div
      className={`rounded-lg border ${tentative ? 'border-dashed' : ''}`}
      style={{
        background: 'var(--bg-card)',
        borderColor: 'var(--border)',
        opacity: tentative ? 0.85 : undefined,
      }}
    >
      <button onClick={onToggle} className="w-full p-3 text-left flex items-start gap-3">
        <span
          className="mt-0.5 w-7 h-7 flex items-center justify-center rounded-full font-bold text-xs flex-shrink-0"
          style={
            tentative
              ? { border: '1px dashed var(--border)', color: 'var(--text-muted)' }
              : { background: color + '22', color }
          }
        >
          {tentative ? '?' : rank}
        </span>
        <div className="flex-1">
          <div className="flex items-center gap-2 flex-wrap">
            <span
              className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded"
              style={
                tentative
                  ? { background: 'var(--bg-hover)', color: 'var(--text-muted)' }
                  : { background: color + '22', color }
              }
            >
              {kindLabel(r.kind)}
            </span>
            <span
              className={tentative ? 'font-medium' : 'font-semibold'}
              style={{ color: tentative ? 'var(--text-secondary)' : 'var(--text-primary)' }}
            >
              {r.title}
            </span>
          </div>
          <p className="text-sm mt-1" style={{ color: 'var(--text-secondary)' }}>
            {r.summary}
          </p>
        </div>
        <div className="flex flex-col items-end gap-1 self-center">
          {tentative ? <BarDistance rec={r} /> : <ScoreBar score={r.score} />}
          {!tentative && r.trend && <TrendChip trend={r.trend} />}
        </div>
        <span className="w-5 text-center self-center" style={{ color: 'var(--text-muted)' }}>
          {isOpen ? '▴' : '▾'}
        </span>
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
      className="flex flex-col items-end self-center min-w-[60px]"
      title={
        `p = ${t.p_value} (needed ${t.p_needed}); z = ${t.z} (needed ${t.z_needed}); ` +
        `${t.sample} ${t.sample_unit} (${t.sample_needed} needed for a firm conclusion)`
      }
    >
      <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
        {tooFew ? 'games' : 'z / needed'}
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
      'Your accuracy drops sharply once your clock runs low in a given time class (bullet, blitz or rapid; daily games have no running clock).',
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
      'Which tactical motif (fork, pin, skewer, …) shows up most among the tactics you missed. This describes your own misses; it is not a comparison: there is no reliable figure for how often players at your level miss each motif, so it does not claim you miss it more than others. It is ranked only on how many of your games it touches.',
    when_triggered:
      'The most common motif among your missed-tactic moves appears in at least 10 of them. A move is counted once even when it carries several motifs.',
    evidence:
      'Motif, number of missed-tactic moves with it, games affected, its share of all your missed-tactic moves, average cp loss, and the count for every motif.',
    actions:
      'Solve Lichess puzzles tagged with the motif (when there\'s a matching theme); review the games where you missed it (the filtered game list); open the Tactical Patterns page on that motif, where each example opens at the missed move.',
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
        className="cursor-pointer select-none px-4 py-2 text-sm font-medium"
        style={{ color: 'var(--text-primary)' }}
      >
        How does this work? {open ? '▴' : '▾'}
      </summary>
      <div className="p-4 border-t" style={{ borderColor: 'var(--border)' }}>
        <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
          Every recommendation is one of the {CATALOGUE_KINDS.length} kinds below. Most compare a
          group of your games or moves with a reference from your own play
          (your overall score, your other phases, your calm clock, what the
          ratings predict, your opponents in the same games) and only show up
          when the gap is both large enough to matter and too large to be
          chance. Two use a fixed reference instead (missed wins: 60%
          converted; hung pieces: 40% of blunders), and the most-missed
          tactic is a description without any comparison. Each shows the
          evidence behind it and proposes one or more concrete training
          actions. Priority is{' '}
          <strong>0.65·severity + 0.35·volume</strong>:
          <em> severity</em> measures how big the gap is, on one scale for
          every kind (0 for the description);{' '}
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
              <div className="flex items-center gap-2 mb-1">
                <span
                  className="text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded"
                  style={{
                    background: KIND_COLORS[kind] + '22',
                    color: KIND_COLORS[kind],
                  }}
                >
                  {KIND_LABELS[kind]}
                </span>
                <span className="font-semibold" style={{ color: 'var(--text-primary)' }}>
                  {c.title}
                </span>
              </div>
              <dl className="text-xs grid grid-cols-1 md:grid-cols-[110px_1fr] gap-x-3 gap-y-1">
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
  const color = pct >= 70 ? '#ef4444' : pct >= 40 ? '#f59e0b' : '#10b981'
  return (
    <div className="flex flex-col items-end self-center min-w-[60px]">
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
