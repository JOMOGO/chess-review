import { Link, useParams, useSearchParams } from 'react-router-dom'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, Cell,
} from 'recharts'
import {
  getMotifs, getMotifExamples, getPunishment,
  type MotifSummary, type PunishExample, type PunishTally, type TimeClassFilter, type TimeRange,
} from '../api/client'
import ClassificationBadge from '../components/ClassificationBadge'
import ResultBadge from '../components/ResultBadge'
import { formatDate } from '../lib/format'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import ExampleCard from '../components/ExampleCard'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { motifColor } from '../lib/palette'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { beforeMove, gameHref, practiceHref, useFromHere } from '../lib/gameLinks'

const MOTIF_LABEL: Record<string, string> = {
  fork: 'Forks',
  pin: 'Pins',
  skewer: 'Skewers',
  discovered_attack: 'Discovered Attacks',
  removal_of_defender: 'Removal of Defender',
  back_rank_mate: 'Back-Rank Mates',
  smothered_mate: 'Smothered Mates',
  trapped_piece: 'Trapped Pieces',
  deflection: 'Deflections',
  pawn_promotion: 'Pawn Promotions',
}

const MOTIF_DESCRIPTION: Record<string, string> = {
  fork: 'Engine could have moved a piece to attack two enemy targets at once. You played something else.',
  pin: 'Engine could have pinned an enemy piece against a more valuable piece behind it. You played something else.',
  skewer: 'Engine could have attacked a valuable enemy piece, forcing it to move and exposing a less valuable piece behind. You played something else.',
  discovered_attack: 'Engine could have moved a piece that, by moving, uncovered an attack from a second piece behind it. You played something else.',
  removal_of_defender: 'Engine could have captured a piece whose only job was defending another piece, leaving that piece hanging. You played something else.',
  back_rank_mate: 'Engine had a short forced mate on the back rank. You played something else.',
  smothered_mate: 'Engine had a knight checkmate where the enemy king was blocked in by its own pieces. You played something else.',
  trapped_piece: 'Engine could have attacked an enemy piece that had no safe square left to go to, and won it. You played something else.',
  deflection: 'Engine could have played a check that forced an enemy piece away from a key defensive duty, winning material on the follow-up. You played something else.',
  pawn_promotion: 'Engine could have pushed a pawn to promotion. You played something else.',
}

// Motif colours: lib/palette.ts (motifColor), values per theme in index.css.

export default function TacticalPatterns() {
  const { id } = useParams<{ id: string }>()
  const [range, setRange] = useTimeRange()
  const [timeClass, setTimeClass] = useTimeClass()
  // The selected motif lives in the URL (?motif=), so "Back" from a game
  // and links from a recommendation land on it.
  const [params, setParams] = useSearchParams()
  const selected = params.get('motif')
  const setSelected = (motif: string | null) => {
    const next = new URLSearchParams(params)
    if (motif) next.set('motif', motif)
    else next.delete('motif')
    setParams(next, { replace: true })
  }
  const from = useFromHere()

  const summaryQuery = useQuery({
    queryKey: ['motifs', id, range, timeClass],
    queryFn: () => getMotifs(id!, range, timeClass),
    enabled: !!id,
  })

  const examplesQuery = useQuery({
    queryKey: ['motifExamples', id, selected, range, timeClass],
    queryFn: () => getMotifExamples(id!, selected!, 20, range, timeClass),
    enabled: !!id && !!selected,
  })

  const data: MotifSummary[] = summaryQuery.data ?? []
  const total = data.reduce((s, d) => s + d.count, 0)
  const chartData = data.map((d) => ({
    label: MOTIF_LABEL[d.motif] ?? d.motif,
    motif: d.motif,
    count: d.count,
    fill: motifColor(d.motif),
  }))

  return (
    <div>
      <BackButton to={'/players/' + id} label="Dashboard" />
      <h1 className="text-2xl font-bold mb-2" style={{ color: 'var(--text-primary)' }}>
        Tactical Patterns
      </h1>
      <p className="mb-3" style={{ color: 'var(--text-secondary)' }}>
        Tactics the engine spotted that you didn&apos;t play. Detected on user
        moves classified as mistake, blunder, or miss where the engine
        recommended a different move.
      </p>

      <div className="flex items-center gap-3 mb-5 flex-wrap">
        <RangeTempoFilters
          range={range}
          onRangeChange={setRange}
          timeClass={timeClass}
          onTimeClassChange={setTimeClass}
        />
        <span className="ml-auto text-xs inline-flex items-center gap-1" style={{ color: 'var(--text-secondary)' }}>
          How are these detected?
          <InfoTip>
            Patterns are matched on the engine&apos;s preferred move and its
            principal variation using piece geometry (attack squares,
            pin/skewer rays, defender removal). No machine learning &mdash;
            so the classifier may miss exotic tactics but rarely
            mislabels what it does flag.
          </InfoTip>
        </span>
      </div>

      {summaryQuery.isLoading ? (
        <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
      ) : summaryQuery.isError ? (
        <QueryError error={summaryQuery.error} onRetry={() => summaryQuery.refetch()} />
      ) : data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No missed tactics found in your analyzed games for this range and
          tempo. Pick a wider range or another tempo.
        </AnalysisEmpty>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-3 mb-6">
            {data.map((d) => {
              const label = MOTIF_LABEL[d.motif] ?? d.motif
              const isSelected = selected === d.motif
              return (
                // The button is laid over the card (not around it) so the
                // InfoTip stays a button of its own, not one nested in another.
                <div
                  key={d.motif}
                  className={`relative text-left rounded-lg p-4 border transition-colors ${
                    isSelected ? 'border-indigo-500' : 'hover:border-indigo-500'
                  }`}
                  style={{
                    background: 'var(--bg-card)',
                    borderColor: isSelected ? '#6366f1' : 'var(--border)',
                  }}
                >
                  <button
                    type="button"
                    onClick={() => setSelected(isSelected ? null : d.motif)}
                    aria-pressed={isSelected}
                    aria-label={`${label}: ${d.count} missed in ${d.games} game${d.games === 1 ? '' : 's'}. Show examples`}
                    className="absolute inset-0 w-full h-full rounded-lg"
                  />
                  <div className="pointer-events-none">
                    <p
                      className="text-sm inline-flex items-center gap-1"
                      style={{ color: 'var(--text-secondary)' }}
                    >
                      {label}
                      <span className="pointer-events-auto relative">
                        <InfoTip label={`About ${label}`}>
                          {MOTIF_DESCRIPTION[d.motif] ??
                            'A tactical pattern detected on the engine’s preferred move.'}
                        </InfoTip>
                      </span>
                    </p>
                    <p className="text-2xl font-bold mt-0.5" style={{ color: motifColor(d.motif) }}>
                      {d.count}
                    </p>
                    <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
                      in {d.games} game{d.games === 1 ? '' : 's'}
                      {d.blunders > 0 && ` · ${d.blunders} blunder${d.blunders === 1 ? '' : 's'}`}
                    </p>
                  </div>
                </div>
              )
            })}
          </div>

          <div
            className="rounded-lg p-4 border mb-6"
            style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', height: 280 }}
          >
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData} margin={{ top: 10, right: 10, left: 0, bottom: 30 }}>
                <XAxis
                  dataKey="label"
                  tick={{ fill: 'var(--chart-axis)', fontSize: 12 }}
                  angle={-20}
                  textAnchor="end"
                  height={50}
                />
                <YAxis tick={{ fill: 'var(--chart-axis)' }} allowDecimals={false} />
                <Tooltip
                  contentStyle={{
                    background: 'var(--tooltip-bg)',
                    border: '1px solid var(--tooltip-border)',
                    color: 'var(--text-primary)',
                  }}
                  cursor={{ fill: 'rgba(99, 102, 241, 0.1)' }}
                />
                <Bar dataKey="count" radius={[4, 4, 0, 0]}>
                  {chartData.map((d) => (
                    <Cell key={d.motif} fill={d.fill} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>

          {selected && (
            <div>
              <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
                <h2 className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>
                  Recent {MOTIF_LABEL[selected] ?? selected}
                </h2>
                <Link
                  to={practiceHref(id!, { motif: selected })}
                  className="text-sm text-indigo-400 hover:text-indigo-300"
                >
                  Practice these →
                </Link>
              </div>
              {examplesQuery.isLoading ? (
                <p style={{ color: 'var(--text-secondary)' }}>Loading...</p>
              ) : examplesQuery.isError ? (
                <QueryError
                  compact
                  message="Could not load the examples."
                  error={examplesQuery.error}
                  onRetry={() => examplesQuery.refetch()}
                />
              ) : (examplesQuery.data ?? []).length === 0 ? (
                <p style={{ color: 'var(--text-muted)' }}>No examples in this range.</p>
              ) : (
                <div className="space-y-1.5">
                  {(examplesQuery.data ?? []).map((ex) => (
                    <ExampleCard
                      key={ex.tactic_id}
                      ex={ex}
                      to={gameHref(ex.game_id, beforeMove(ex.ply))}
                      from={from}
                    />
                  ))}
                </div>
              )}
            </div>
          )}

          <p className="mt-6 text-xs" style={{ color: 'var(--text-muted)' }}>
            {total} tactical opportunity{total === 1 ? '' : 'ies'} missed across the selected range.
          </p>
        </>
      )}

      <PunishmentSection playerId={id!} range={range} timeClass={timeClass} />
    </div>
  )
}

const PHASE_LABEL: Record<string, string> = {
  opening: 'Opening',
  middlegame: 'Middlegame',
  endgame: 'Endgame',
}
const SEVERITY_LABEL: Record<string, string> = {
  blunder: 'Blunders and misses',
  mistake: 'Mistakes',
}
const OUTCOME_COLOR = {
  punished: 'var(--cls-best)',
  partly: 'var(--cls-inaccuracy)',
  missed: 'var(--cls-blunder)',
}

const shareText = (x: number | null) => (x == null ? '–' : `${Math.round(x * 100)}%`)

/** "12. Nf3" / "12... Nc6" for a move at `ply`. */
function moveText(ply: number, san: string): string {
  return `${Math.floor((ply + 1) / 2)}${ply % 2 === 1 ? '.' : '...'} ${san}`
}

// Do you punish your opponents' errors? Its own query and its own URL
// selection (?punish=<motif>, also used by recommendation links), so it shows
// even when you have no missed tactics of your own.
function PunishmentSection({
  playerId,
  range,
  timeClass,
}: {
  playerId: string
  range: TimeRange
  timeClass: TimeClassFilter
}) {
  const [params, setParams] = useSearchParams()
  const punish = params.get('punish')
  const setPunish = (motif: string | null) => {
    const next = new URLSearchParams(params)
    if (motif) next.set('punish', motif)
    else next.delete('punish')
    setParams(next, { replace: true })
  }
  const from = useFromHere()

  const query = useQuery({
    queryKey: ['punishment', playerId, range, timeClass, punish],
    queryFn: () => getPunishment(playerId, range, timeClass, punish ?? undefined),
    placeholderData: keepPreviousData,
  })

  const heading = (
    <h2
      className="text-lg font-semibold mb-1 inline-flex items-center gap-1.5"
      style={{ color: 'var(--text-primary)' }}
    >
      Punishing your opponents&apos; errors
      <InfoTip label="How punishing is counted" wide>
        <span className="block">
          An <strong>opportunity</strong> is an opponent move graded mistake,
          blunder or miss that you had to answer.
        </span>
        <span className="block mt-1">
          <strong>Punished</strong>: your very next move was graded best or
          good, so you kept (nearly) all of what the error gave you.{' '}
          <strong>Partly</strong>: your reply was an inaccuracy.{' '}
          <strong>Missed</strong>: your reply was itself a mistake, blunder or
          miss.
        </span>
        <span className="block mt-1">
          Not counted: an error that ended the game, and a reply that was your
          only legal move.
        </span>
        <span className="block mt-1">
          <strong>Motif</strong>: the tactic in the engine&apos;s punishing line
          (the same detector as the missed tactics above), whether or not you
          found it.
        </span>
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
          message="Couldn't load how you punish your opponents' errors."
          error={query.error}
          onRetry={() => query.refetch()}
        />
      </section>
    )
  }

  const data = query.data!
  if (data.opportunities === 0) {
    return (
      <section className="mt-10">
        {heading}
        <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
          No opponent errors to answer in your analysed games in this range and
          tempo. Pick a wider range or another tempo.
        </p>
      </section>
    )
  }

  const punishLabel = punish ? MOTIF_LABEL[punish] ?? punish.replace(/_/g, ' ') : null

  return (
    <section className="mt-10">
      {heading}
      <p className="text-sm mb-3" style={{ color: 'var(--text-secondary)' }}>
        When your opponent made a mistake, blunder or miss, did your reply take
        advantage of it?
      </p>

      <div
        className="rounded-lg p-4 border mb-4"
        style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      >
        <p className="text-sm mb-2" style={{ color: 'var(--text-secondary)' }}>
          You punished{' '}
          <b style={{ color: 'var(--text-primary)' }}>
            {data.punished.toLocaleString()} of {data.opportunities.toLocaleString()}
          </b>{' '}
          opponent errors ({shareText(data.punished_share)}); partly {data.partly.toLocaleString()},
          missed {data.missed.toLocaleString()}.
        </p>
        <OutcomeBar t={data} />
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">
        <TallyTable
          title="By the opponent's error"
          rows={data.by_severity.map((r) => ({ key: r.severity, label: SEVERITY_LABEL[r.severity] ?? r.severity, t: r }))}
        />
        <TallyTable
          title="By phase"
          rows={data.by_phase.map((r) => ({ key: r.phase, label: PHASE_LABEL[r.phase] ?? r.phase, t: r }))}
        />
      </div>

      {data.by_motif.length > 0 && (
        <div
          className="rounded-lg border mb-4"
          style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
        >
          <p className="text-xs uppercase tracking-wide px-3 pt-3 pb-1" style={{ color: 'var(--text-muted)' }}>
            By motif in the punishing line
          </p>
          <p className="text-xs px-3 pb-2" style={{ color: 'var(--text-muted)' }}>
            {data.with_motif.toLocaleString()} of the {data.opportunities.toLocaleString()} opportunities
            had a recognised tactic in the engine&apos;s line. A motif with only a few
            opportunities says little on its own; the recommendations only compare
            motifs with at least 20. Pick a motif to see where you missed it.
          </p>
          <div>
            {data.by_motif.map((r) => {
              const label = MOTIF_LABEL[r.motif] ?? r.motif.replace(/_/g, ' ')
              const isSelected = punish === r.motif
              return (
                <button
                  key={r.motif}
                  type="button"
                  aria-pressed={isSelected}
                  onClick={() => setPunish(isSelected ? null : r.motif)}
                  className={`w-full grid grid-cols-[1fr_auto_auto] md:grid-cols-[1fr_140px_auto_auto] gap-3 items-center px-3 py-2 border-t text-left text-sm transition-colors ${
                    isSelected ? '' : 'hover:bg-gray-700/50'
                  }`}
                  style={{
                    borderColor: 'var(--border)',
                    background: isSelected ? 'var(--bg-hover)' : undefined,
                    boxShadow: isSelected ? 'inset 3px 0 0 var(--accent-bg)' : undefined,
                  }}
                >
                  <span className="inline-flex items-center gap-2 min-w-0">
                    <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ background: motifColor(r.motif) }} aria-hidden />
                    <span className="truncate" style={{ color: motifColor(r.motif) }}>{label}</span>
                  </span>
                  <span className="hidden md:block"><OutcomeBar t={r} compact /></span>
                  <span className="text-xs whitespace-nowrap" style={{ color: 'var(--text-secondary)' }}>
                    {r.punished}/{r.opportunities} punished · {r.partly} partly · {r.missed} missed
                  </span>
                  <span className="font-semibold w-12 text-right" style={{ color: 'var(--text-primary)' }}>
                    {shareText(r.punished_share)}
                  </span>
                </button>
              )
            })}
          </div>
        </div>
      )}

      <div className="flex items-center gap-3 mb-2 flex-wrap">
        <h3 className="text-base font-semibold" style={{ color: 'var(--text-primary)' }}>
          Missed opportunities{punishLabel ? `: ${punishLabel}` : ''}
        </h3>
        {punish && (
          <button
            type="button"
            onClick={() => setPunish(null)}
            className="text-xs px-2 py-0.5 rounded border hover:border-indigo-500"
            style={{ borderColor: 'var(--border)', color: 'var(--text-secondary)' }}
          >
            Show all motifs
          </button>
        )}
        {query.isFetching && (
          <span className="text-xs" style={{ color: 'var(--text-muted)' }}>Updating…</span>
        )}
      </div>
      {data.examples.length === 0 ? (
        <p className="text-sm" style={{ color: 'var(--text-muted)' }}>
          {punish
            ? `No missed opportunities with ${punishLabel} in this range.`
            : 'No missed opportunities in this range: you answered every opponent error at least partly.'}
        </p>
      ) : (
        <div className="space-y-1.5">
          {data.examples.map((ex) => (
            <PunishCard key={`${ex.game_id}-${ex.ply}`} ex={ex} from={from} />
          ))}
        </div>
      )}
    </section>
  )
}

function OutcomeBar({ t, compact = false }: { t: PunishTally; compact?: boolean }) {
  const parts = [
    { key: 'punished', label: 'Punished', n: t.punished, color: OUTCOME_COLOR.punished },
    { key: 'partly', label: 'Partly', n: t.partly, color: OUTCOME_COLOR.partly },
    { key: 'missed', label: 'Missed', n: t.missed, color: OUTCOME_COLOR.missed },
  ]
  const total = t.opportunities || 1
  return (
    <div>
      <div
        className={`${compact ? 'h-1.5' : 'h-2.5'} rounded overflow-hidden flex`}
        style={{ background: 'var(--bg-hover)' }}
        aria-hidden
      >
        {parts.map((p) => p.n > 0 && (
          <div key={p.key} style={{ width: `${(p.n / total) * 100}%`, background: p.color }} />
        ))}
      </div>
      {!compact && (
        <div className="flex gap-4 mt-1.5 text-xs flex-wrap">
          {parts.map((p) => (
            <span key={p.key} className="inline-flex items-center gap-1">
              <span className="inline-block w-2 h-2 rounded-sm" style={{ background: p.color }} aria-hidden />
              <span style={{ color: p.color }}>{p.label}</span>
              <span style={{ color: 'var(--text-secondary)' }}>{p.n.toLocaleString()}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  )
}

function TallyTable({
  title,
  rows,
}: {
  title: string
  rows: { key: string; label: string; t: PunishTally }[]
}) {
  return (
    <div
      className="rounded-lg p-3 border"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <p className="text-xs uppercase tracking-wide mb-2" style={{ color: 'var(--text-muted)' }}>{title}</p>
      <div className="space-y-2">
        {rows.map((r) => (
          <div key={r.key}>
            <div className="flex justify-between text-sm">
              <span style={{ color: 'var(--text-primary)' }}>{r.label}</span>
              <span style={{ color: 'var(--text-secondary)' }}>
                {r.t.punished}/{r.t.opportunities} punished
                <b className="ml-2" style={{ color: 'var(--text-primary)' }}>{shareText(r.t.punished_share)}</b>
              </span>
            </div>
            <div className="mt-1"><OutcomeBar t={r.t} compact /></div>
          </div>
        ))}
      </div>
    </div>
  )
}

/** A missed opportunity, opening at the position you faced (after the opponent's error). */
function PunishCard({ ex, from }: { ex: PunishExample; from: string }) {
  return (
    <Link
      to={gameHref(ex.game_id, beforeMove(ex.ply))}
      state={{ from }}
      title="Opens at the position after your opponent's error"
      className="block rounded-lg p-3 border hover:border-indigo-500 transition-colors"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <div className="flex justify-between items-center gap-3">
        <div className="flex items-center gap-2 flex-wrap text-sm">
          <span style={{ color: 'var(--text-muted)' }}>Opponent</span>
          <span className="font-mono" style={{ color: 'var(--text-primary)' }}>
            {moveText(ex.ply - 1, ex.opponent_san)}
          </span>
          <ClassificationBadge classification={ex.opponent_classification} size="xs" />
          <span className="ml-2" style={{ color: 'var(--text-muted)' }}>you</span>
          <span className="font-mono" style={{ color: 'var(--text-primary)' }}>
            {moveText(ex.ply, ex.san)}
          </span>
          {ex.classification && <ClassificationBadge classification={ex.classification} size="xs" />}
          {ex.best_move_san && (
            <>
              <span className="ml-2" style={{ color: 'var(--text-muted)' }}>engine</span>
              <span className="font-mono" style={{ color: 'var(--text-primary)' }}>{ex.best_move_san}</span>
            </>
          )}
        </div>
        <ResultBadge result={ex.user_result} className="text-sm" />
      </div>
      <div className="flex justify-between text-xs mt-1 gap-3" style={{ color: 'var(--text-muted)' }}>
        <span className="truncate">
          {ex.opening_name ?? '?'}
          {ex.motifs.length > 0 && (
            <>
              {' · '}
              {ex.motifs.map((m, i) => (
                <span key={m} style={{ color: motifColor(m) }}>
                  {i > 0 && ', '}
                  {MOTIF_LABEL[m] ?? m.replace(/_/g, ' ')}
                </span>
              ))}
            </>
          )}
        </span>
        <span className="flex-shrink-0">{formatDate(ex.played_at)}</span>
      </div>
    </Link>
  )
}
