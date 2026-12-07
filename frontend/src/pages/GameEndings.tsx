import type { ReactNode } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  getGameEndings,
  type EndingExample,
  type GameEndings as GameEndingsData,
  type TimeClassFilter,
  type TimeRange,
} from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import ResultBadge from '../components/ResultBadge'
import { LoadingRegion, Skeleton, SkeletonCard, SkeletonText } from '../components/Skeleton'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { usePlayerProviders } from '../lib/usePlayerData'
import { providersName } from '../lib/provider'
import { gameHref, useFromHere, withScope } from '../lib/gameLinks'
import { usePageWidth } from '../lib/pageWidth'
import {
  colorIcon, formatDate, formatUserEval, plural, resultColor, terminationLabel,
} from '../lib/format'

const OUTCOME_TITLE: Record<string, string> = { win: 'Wins', draw: 'Draws', loss: 'Losses' }

// Draw reasons that "drawn from a won position" looks at (a draw you chose
// or walked into, not one the rules forced on a dead position).
const CHOSEN_DRAWS = ['agreement', 'repetition', 'stalemate'] as const
const CHOSEN_DRAW_PHRASE: Record<string, [string, string]> = {
  agreement: ['draw by agreement', 'draws by agreement'],
  repetition: ['draw by repetition', 'draws by repetition'],
  stalemate: ['stalemate', 'stalemates'],
}

const pct = (n: number, d: number) => (d > 0 ? `${Math.round((n / d) * 100)}%` : '–')
// "All 12 resignations", but "The 1 resignation".
const allOf = (n: number) => (n === 1 ? 'The' : 'All')

export default function GameEndings() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // A data page: lists side by side on a wide window (lib/pageWidth.ts).
  usePageWidth('wide')

  const query = useQuery({
    queryKey: ['gameEndings', id, range, timeClass],
    queryFn: () => getGameEndings(id!, range, timeClass),
    enabled: !!id,
  })

  // The page's top, also while its data loads (the definitions need the
  // thresholds from the data: a placeholder for their "i" until then).
  const header = (definitions: ReactNode) => (
    <>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Game Endings
      </h1>
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        How your wins, draws and losses ended, and three kinds of ending worth a
        second look: losses on time, resignations in a position that was still
        holdable, and draws from a won position.
      </p>

      <div className="filter-row mb-5">
        <RangeTempoFilters
          range={range}
          onRangeChange={setRange}
          timeClass={timeClass}
          onTimeClassChange={setTimeClass}
        />
        <span className="ml-auto text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          How are positions judged?
          {definitions ?? <Skeleton className="size-4 rounded-full" />}
        </span>
      </div>
    </>
  )

  if (query.isLoading) {
    return (
      <div>
        {header(null)}
        <GameEndingsSkeleton />
      </div>
    )
  }
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />
  const data = query.data!

  return (
    <div>
      {header(
        <InfoTip wide align="right" side="bottom">
          <Definitions data={data} />
        </InfoTip>,
      )}

      {data.games === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No finished games in this range and tempo. Pick a wider range or
          another tempo.
        </AnalysisEmpty>
      ) : (
        <>
          <p className="text-xs mb-4 max-w-4xl" style={{ color: 'var(--text-muted)' }}>
            {plural(data.games, 'game')} with a result, {data.analyzed_games.toLocaleString()} of
            them analysed. The reasons below cover every game; the three endings
            further down need an eval, so they only look at analysed games.
          </p>
          <Outcomes data={data} playerId={id!} range={range} timeClass={timeClass} />
          <div className={ENDINGS_COLUMNS}>
            <TimeLosses data={data} playerId={id!} range={range} timeClass={timeClass} />
            <div className="min-w-0">
              <ResignedHoldable data={data} playerId={id!} range={range} timeClass={timeClass} />
              <DrawnFromWon data={data} playerId={id!} range={range} timeClass={timeClass} />
            </div>
          </div>
        </>
      )}
    </div>
  )
}

// From 2xl: lost on time on the left, the two shorter endings stacked on the
// right; below that one column, as before.
const ENDINGS_COLUMNS = '2xl:grid 2xl:grid-cols-2 2xl:gap-x-6 2xl:items-start'
const OUTCOME_GRID = 'grid grid-cols-1 md:grid-cols-3 gap-3'

/** The page while its data loads: the summary line, the three outcome cards
 * and the three endings, each a title and its card. */
function GameEndingsSkeleton() {
  const section = (lines: number) => (
    <div className="mb-8">
      <SkeletonText className="text-lg font-semibold w-64 mb-2" />
      <SkeletonCard className="p-4 mb-3">
        {Array.from({ length: lines }, (_, i) => (
          <SkeletonText key={i} className={`text-sm max-w-3xl ${i === lines - 1 ? 'w-1/2' : 'w-full'}`} />
        ))}
        <SkeletonText className="text-sm w-60 mt-3" />
      </SkeletonCard>
    </div>
  )
  return (
    <LoadingRegion label="Loading...">
      <SkeletonText className="text-xs w-full max-w-xl mb-4" />
      <section className="mb-8">
        <SkeletonText className="text-lg font-semibold w-52 mb-2" />
        <div className={OUTCOME_GRID}>
          {[0, 1, 2].map((i) => (
            <SkeletonCard key={i} className="p-4">
              <div className="flex items-baseline justify-between mb-2">
                <SkeletonText className="w-16" />
                <SkeletonText className="text-sm w-20" />
              </div>
              <div className="space-y-1.5">
                {[0, 1, 2, 3].map((j) => (
                  <div key={j}>
                    <div className="flex justify-between gap-3 text-xs">
                      <SkeletonText className="w-24" />
                      <SkeletonText className="w-16" />
                    </div>
                    <Skeleton className="h-1.5 mt-0.5" />
                  </div>
                ))}
              </div>
            </SkeletonCard>
          ))}
        </div>
      </section>
      <div className={ENDINGS_COLUMNS}>
        {section(3)}
        <div className="min-w-0">
          {section(2)}
          {section(2)}
        </div>
      </div>
    </LoadingRegion>
  )
}

function Definitions({ data }: { data: GameEndingsData }) {
  const w = (data.thresholds.winning_cp / 100).toFixed(1)
  return (
    <>
      <span className="block">
        <strong>Eval at the end</strong> is the engine&apos;s evaluation after the
        last move, from your side (for a loss on time: the position when your
        flag fell).
      </span>
      <span className="block mt-1">
        <strong>Winning</strong>: +{w} or better for you. <strong>Clearly lost</strong>:
        {' '}-{w} or worse (a forced mate against you counts as lost).{' '}
        <strong>Holdable</strong>: not clearly lost, so winning or roughly balanced.
      </span>
      <span className="block mt-1">
        <strong>Won position</strong> (for draws): at least +{w} for{' '}
        {data.thresholds.won_min_plies} consecutive plies, still held at the last or
        second-to-last ply.
      </span>
      <span className="block mt-1">
        Daily games lost on time are counted but get no eval: you stopped moving
        for days, there is no moment the flag fell.
      </span>
    </>
  )
}

interface SectionProps {
  data: GameEndingsData
  playerId: string
  range: TimeRange
  timeClass: TimeClassFilter
}

/** The game list filtered on one reason and result, in this range and tempo. */
function listHref(
  playerId: string, reason: string, result: string, range: TimeRange, timeClass: TimeClassFilter,
): string {
  return withScope(
    `/players/${playerId}/games?termination=${reason}&result=${result}`, range, timeClass,
  )
}

function Card({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <div
      className={`rounded-lg p-4 border ${className}`}
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      {children}
    </div>
  )
}

function SectionTitle({ children, info }: { children: ReactNode; info?: ReactNode }) {
  return (
    <h2
      className="text-lg font-semibold mb-2 inline-flex items-center gap-1.5"
      style={{ color: 'var(--text-primary)' }}
    >
      {children}
      {info && <InfoTip label={`About ${String(children)}`} wide>{info}</InfoTip>}
    </h2>
  )
}

function ListLink({ to, children }: { to: string; children: ReactNode }) {
  return (
    <Link to={to} className="text-sm text-indigo-400 hover:text-indigo-300">
      {children} →
    </Link>
  )
}

// (a) How your wins, draws and losses ended.
function Outcomes({ data, playerId, range, timeClass }: SectionProps) {
  const providers = usePlayerProviders(playerId)
  return (
    <section className="mb-8">
      <SectionTitle>How your games ended</SectionTitle>
      <div className={OUTCOME_GRID}>
        {data.outcomes.map((o) => (
          <Card key={o.result}>
            <div className="flex items-baseline justify-between mb-2">
              <span className="font-semibold" style={{ color: resultColor(o.result) }}>
                {OUTCOME_TITLE[o.result] ?? o.result}
              </span>
              <span className="text-sm" style={{ color: 'var(--text-secondary)' }}>
                {o.games.toLocaleString()} ({pct(o.games, data.games)})
              </span>
            </div>
            {o.reasons.length === 0 ? (
              <p className="text-xs" style={{ color: 'var(--text-muted)' }}>None in this range.</p>
            ) : (
              <ul className="space-y-1.5">
                {o.reasons.map((r) => {
                  const share = o.games > 0 ? r.count / o.games : 0
                  return (
                    <li key={r.reason}>
                      <Link
                        to={listHref(playerId, r.reason, o.result, range, timeClass)}
                        className="block rounded px-1 -mx-1 hover:bg-raised"
                        title={`Show these ${r.count} games in the game list`}
                      >
                        <div className="flex justify-between text-xs">
                          <span style={{ color: 'var(--text-primary)' }}>{terminationLabel(r.reason)}</span>
                          <span style={{ color: 'var(--text-secondary)' }}>
                            {r.count.toLocaleString()} · {Math.round(share * 100)}%
                          </span>
                        </div>
                        <div
                          className="h-1.5 rounded mt-0.5 overflow-hidden"
                          style={{ background: 'var(--bg-hover)' }}
                          aria-hidden
                        >
                          <div
                            className="h-full rounded"
                            style={{ width: `${Math.max(2, share * 100)}%`, background: resultColor(o.result) }}
                          />
                        </div>
                      </Link>
                    </li>
                  )
                })}
              </ul>
            )}
          </Card>
        ))}
      </div>
      {data.unknown_reason_games > 0 && (
        <p className="text-xs mt-2" style={{ color: 'var(--text-muted)' }}>
          {plural(data.unknown_reason_games, 'game')} without a readable reason
          {providers ? ` from ${providersName(providers)}` : ''}
          {data.unknown_reason_games === 1 ? ' is' : ' are'} listed as Unknown.
        </p>
      )}
    </section>
  )
}

// (b) Lost on time.
function TimeLosses({ data, playerId, range, timeClass }: SectionProps) {
  const t = data.time_losses
  const clocked = t.count - t.daily
  const withoutEval = clocked - t.analyzed
  return (
    <section className="mb-8 min-w-0">
      <SectionTitle
        info={
          <>
            A loss on time is judged by the eval after your last move: the
            position when the flag fell. Winning means +2.0 or better for you,
            clearly lost -2.0 or worse; anything in between is balanced.
            Winning and balanced together are the holdable ones. Daily games
            have no flag moment and get no eval.
          </>
        }
      >
        Lost on time
      </SectionTitle>
      <Card className="mb-3">
        {t.count === 0 ? (
          <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
            None of your {plural(t.losses, 'loss', 'losses')} in this range was on time.
            {t.time_wins > 0 && ` Your opponents lost ${plural(t.time_wins, 'game')} on time against you.`}
          </p>
        ) : (
          <>
            <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
              <b style={{ color: 'var(--text-primary)' }}>{t.count.toLocaleString()}</b> of your{' '}
              {plural(t.losses, 'loss', 'losses')} ({pct(t.count, t.losses)}) were on time. Your
              opponents lost {plural(t.time_wins, 'game')} on time against you.
              {t.daily > 0 && (
                <>
                  {' '}{t.daily} of your losses on time {t.daily === 1 ? 'was a daily game' : 'were daily games'}:
                  no flag moment, so no eval.
                </>
              )}
            </p>
            {clocked > 0 && (
              <>
                <p className="text-xs uppercase tracking-wide mt-3 mb-1.5" style={{ color: 'var(--text-muted)' }}>
                  Outlook when the flag fell ({plural(t.analyzed, 'analysed loss', 'analysed losses')} with a running clock)
                </p>
                {t.analyzed === 0 ? (
                  <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
                    None of these losses has been analysed yet.
                  </p>
                ) : (
                  <>
                    <OutlookBar winning={t.winning} balanced={t.balanced} lost={t.lost} />
                    <p className="text-sm mt-2" style={{ color: 'var(--text-secondary)' }}>
                      {t.holdable === 0
                        ? `None of your ${plural(t.analyzed, 'analysed loss', 'analysed losses')} on time came in a holdable position: each was already clearly lost when the flag fell.`
                        : <>
                            <b style={{ color: 'var(--text-primary)' }}>{t.holdable} of {t.analyzed}</b>{' '}
                            ({pct(t.holdable, t.analyzed)}) came in a position that was not lost: the clock,
                            not the board, decided {t.holdable === 1 ? 'it' : 'them'}.
                          </>}
                    </p>
                  </>
                )}
                {withoutEval > 0 && (
                  <p className="text-xs mt-1" style={{ color: 'var(--text-muted)' }}>
                    {plural(withoutEval, 'clocked loss', 'clocked losses')} on time not judged (not analysed yet, or no eval).
                  </p>
                )}
              </>
            )}
            <div className="mt-3">
              <ListLink to={listHref(playerId, 'timeout', 'loss', range, timeClass)}>
                {allOf(t.count)} {plural(t.count, 'loss', 'losses')} on time in the game list
              </ListLink>
            </div>
          </>
        )}
      </Card>
      <Examples
        examples={t.examples}
        total={t.holdable}
        title="Lost on time in a holdable position"
      />
    </section>
  )
}

function OutlookBar({ winning, balanced, lost }: { winning: number; balanced: number; lost: number }) {
  const total = winning + balanced + lost
  const parts = [
    { key: 'winning', label: 'Winning', n: winning, color: 'var(--result-win)' },
    { key: 'balanced', label: 'Balanced', n: balanced, color: 'var(--text-secondary)' },
    { key: 'lost', label: 'Lost', n: lost, color: 'var(--result-loss)' },
  ]
  return (
    <div>
      <div className="h-2.5 rounded overflow-hidden flex" style={{ background: 'var(--bg-hover)' }} aria-hidden>
        {parts.map((p) => p.n > 0 && (
          <div key={p.key} style={{ width: `${(p.n / total) * 100}%`, background: p.color }} />
        ))}
      </div>
      <div className="flex gap-4 mt-1.5 text-xs flex-wrap">
        {parts.map((p) => (
          <span key={p.key} className="inline-flex items-center gap-1">
            <span className="inline-block w-2 h-2 rounded-sm" style={{ background: p.color }} aria-hidden />
            <span style={{ color: p.color }}>{p.label}</span>
            <span style={{ color: 'var(--text-secondary)' }}>
              {p.n} ({pct(p.n, total)})
            </span>
          </span>
        ))}
      </div>
    </div>
  )
}

// (c) Resigned in a holdable position.
function ResignedHoldable({ data, playerId, range, timeClass }: SectionProps) {
  const r = data.resigned_holdable
  return (
    <section className="mb-8">
      <SectionTitle
        info={
          <>
            A resignation counts when the eval after the last move was not
            clearly lost: better than -2.0 for you (a forced mate against you
            counts as lost). The engine may see a defence you did not; it does
            not mean the game was easy to hold.
          </>
        }
      >
        Resigned in a holdable position
      </SectionTitle>
      <Card className="mb-3">
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          {r.resignations === 0
            ? 'You did not resign any game in this range.'
            : r.analyzed === 0
              ? `You resigned ${plural(r.resignations, 'game')}; none of them has been analysed yet.`
              : r.count === 0
                ? `None of your ${plural(r.analyzed, 'analysed resignation')} came in a holdable position: each was clearly lost.`
                : <>
                    <b style={{ color: 'var(--text-primary)' }}>{r.count} of your {plural(r.analyzed, 'analysed resignation')}</b>{' '}
                    ({pct(r.count, r.analyzed)}) came in a position that was not clearly lost.
                  </>}
          {r.resignations > 0 && r.analyzed > 0 && r.analyzed < r.resignations &&
            ` ${r.resignations - r.analyzed} of your ${plural(r.resignations, 'resignation')} ${r.resignations - r.analyzed === 1 ? 'is' : 'are'} not analysed yet.`}
        </p>
        {r.resignations > 0 && (
          <div className="mt-3">
            <ListLink to={listHref(playerId, 'resignation', 'loss', range, timeClass)}>
              {allOf(r.resignations)} {plural(r.resignations, 'resignation')} in the game list
            </ListLink>
          </div>
        )}
      </Card>
      <Examples examples={r.examples} total={r.count} title="Resigned while holdable" />
    </section>
  )
}

// (d) Drawn from a won position.
function DrawnFromWon({ data, playerId, range, timeClass }: SectionProps) {
  const d = data.drawn_from_won
  const drawReasons = data.outcomes.find((o) => o.result === 'draw')?.reasons ?? []
  const links = CHOSEN_DRAWS
    .map((reason) => ({ reason, count: drawReasons.find((r) => r.reason === reason)?.count ?? 0 }))
    .filter((l) => l.count > 0)
  return (
    <section className="mb-8">
      <SectionTitle
        info={
          <>
            A draw by agreement, repetition or stalemate counts when you held a
            won position at the end: at least +2.0 for{' '}
            {data.thresholds.won_min_plies} consecutive plies, still held at the
            last or second-to-last ply (the drawing move itself can throw the
            win away). Other draws (insufficient material, 50-move rule, time
            against insufficient material) are not looked at.
          </>
        }
      >
        Drawn from a won position
      </SectionTitle>
      <Card className="mb-3">
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          {d.draws === 0
            ? 'No draws by agreement, repetition or stalemate in this range.'
            : d.analyzed === 0
              ? `You drew ${plural(d.draws, 'game')} by agreement, repetition or stalemate; none of them has been analysed yet.`
              : d.count === 0
                ? `None of your ${plural(d.analyzed, 'analysed draw')} by agreement, repetition or stalemate came from a won position.`
                : <>
                    <b style={{ color: 'var(--text-primary)' }}>{d.count} of your {plural(d.analyzed, 'analysed draw')}</b>{' '}
                    by agreement, repetition or stalemate ({pct(d.count, d.analyzed)}) came from a won position.
                  </>}
          {d.draws > 0 && d.analyzed > 0 && d.analyzed < d.draws &&
            ` ${d.draws - d.analyzed} of these ${plural(d.draws, 'draw')} ${d.draws - d.analyzed === 1 ? 'is' : 'are'} not analysed yet.`}
          {d.draws > 0 &&
            ' Draws for other reasons (insufficient material, the 50-move rule) are not counted here.'}
        </p>
        {links.length > 0 && (
          <div className="mt-3 flex gap-4 flex-wrap">
            {links.map((l) => (
              <ListLink key={l.reason} to={listHref(playerId, l.reason, 'draw', range, timeClass)}>
                {allOf(l.count)} {l.count} {CHOSEN_DRAW_PHRASE[l.reason][l.count === 1 ? 0 : 1]}
              </ListLink>
            ))}
          </div>
        )}
      </Card>
      <Examples examples={d.examples} total={d.count} title="Drawn from a won position" wonDraw />
    </section>
  )
}

function Examples({
  examples,
  total,
  title,
  wonDraw = false,
}: {
  examples: EndingExample[]
  total: number
  title: string
  /** Draws from a won position: say so instead of showing the last eval. */
  wonDraw?: boolean
}) {
  const from = useFromHere()
  if (examples.length === 0) return null
  return (
    <div>
      <p className="text-xs uppercase tracking-wide mb-1.5" style={{ color: 'var(--text-muted)' }}>
        {title}
        {total > examples.length && ` · the newest ${examples.length} of ${total}`}
      </p>
      <div className="space-y-1.5">
        {examples.map((ex) => (
          <EndingCard key={ex.game_id} ex={ex} from={from} wonDraw={wonDraw} />
        ))}
      </div>
    </div>
  )
}

/** One game, opened at its final position. */
function EndingCard({ ex, from, wonDraw }: { ex: EndingExample; from: string; wonDraw: boolean }) {
  const moveNo = Math.ceil(ex.final_ply / 2)
  return (
    <Link
      to={gameHref(ex.game_id, ex.final_ply)}
      state={{ from }}
      title="Opens at the final position"
      className="block rounded-lg p-3 border hover:border-indigo-500 transition-colors"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <div className="flex justify-between items-center gap-3">
        <div className="flex items-center gap-3 flex-wrap min-w-0">
          <span aria-hidden>{colorIcon(ex.user_color)}</span>
          <ResultBadge result={ex.user_result} variant="label" className="text-sm" />
          <span className="text-sm" style={{ color: 'var(--text-primary)' }}>
            {terminationLabel(ex.termination)}
          </span>
          {wonDraw ? (
            // The drawing move itself often leaves 0.00 (stalemate,
            // repetition), so the last eval says little here.
            <span
              className="text-xs px-1.5 py-0.5 rounded"
              style={{ background: 'var(--bg-hover)', color: 'var(--text-primary)' }}
              title={`Eval after the last move: ${formatUserEval(ex.final_eval_cp)}. The won position was held at the last or second-to-last ply.`}
            >
              won position at the end
            </span>
          ) : (
            <span
              className="text-xs font-mono px-1.5 py-0.5 rounded"
              style={{ background: 'var(--bg-hover)', color: 'var(--text-primary)' }}
              title="Eval after the last move, from your side"
            >
              {formatUserEval(ex.final_eval_cp)} at the end
            </span>
          )}
        </div>
        <span className="text-xs flex-shrink-0" style={{ color: 'var(--text-muted)' }}>
          {formatDate(ex.played_at)}
        </span>
      </div>
      <div className="flex justify-between text-xs mt-1 gap-3" style={{ color: 'var(--text-muted)' }}>
        <span className="truncate min-w-0">{ex.opening_name ?? '?'}</span>
        <span className="flex-shrink-0">
          {ex.time_class}
          {ex.opponent_rating != null && ` · vs ${ex.opponent_rating}`}
          {` · move ${moveNo}`}
        </span>
      </div>
    </Link>
  )
}
