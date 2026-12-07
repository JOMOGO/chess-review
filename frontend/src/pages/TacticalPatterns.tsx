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
import { formatDate, plural } from '../lib/format'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import ExampleCard, { ExampleCardSkeleton } from '../components/ExampleCard'
import {
  ChartSkeleton, LoadingRegion, Skeleton, SkeletonCard, SkeletonText, StatCardSkeleton,
} from '../components/Skeleton'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import MotifName, { MotifExplanation } from '../components/MotifName'
import { motifColor } from '../lib/palette'
import { motifDescription, motifInSentence, motifLabel } from '../lib/motifs'
import { useMotifHostTip } from '../lib/useMotifHostTip'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { beforeMove, gameHref, practiceHref, useFromHere } from '../lib/gameLinks'
import { usePageWidth } from '../lib/pageWidth'
import { useMinWidth } from '../lib/useMinWidth'

// Motif colours: lib/palette.ts (motifColor), values per theme in index.css.

// Marks a motif name inside a button or link that has an explanation on
// hover/focus (the same dotted underline as a MotifName).
const DOTTED = 'underline decoration-dotted underline-offset-2'

// The motif cards above their chart; from 2xl side by side (cards 3/5,
// chart 2/5). The cards fill auto-fill columns: two at 400 px, four at 1280
// and in the 2xl column.
const MOTIF_LAYOUT = 'grid grid-cols-1 gap-6 mb-6 items-start 2xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]'
const MOTIF_GRID = 'card-grid gap-3 [--card-min:10rem] md:[--card-min:13rem] lg:[--card-min:15.5rem] 2xl:[--card-min:13rem]'
const MOTIF_CHART_HEIGHT = 'h-[280px]'
// Two columns of examples on a wide screen.
const EXAMPLES_GRID = 'grid grid-cols-1 gap-1.5 2xl:grid-cols-2'
const TALLY_GRID = 'grid grid-cols-1 md:grid-cols-2 gap-3 mb-4'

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
  // Motif cards and their chart side by side on a wide screen.
  usePageWidth('wide')
  // Below sm the motif names under the bars are tilted further, so that all
  // of them fit instead of every other one dropping out.
  const narrow = !useMinWidth(640)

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
    label: motifLabel(d.motif),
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
      <p className="mb-3 max-w-4xl" style={{ color: 'var(--text-secondary)' }}>
        Tactics the engine spotted that you didn&apos;t play. Detected on user
        moves classified as mistake, blunder, or miss where the engine
        recommended a different move.
      </p>

      <div className="filter-row mb-5">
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
        <LoadingRegion label="Loading...">
          <div className={MOTIF_LAYOUT}>
            <div className={MOTIF_GRID}>
              {Array.from({ length: 8 }, (_, i) => (
                <StatCardSkeleton key={i} sub="text-xs mt-0.5" value="text-2xl font-bold mt-0.5" />
              ))}
            </div>
            <ChartSkeleton className={`min-w-0 ${MOTIF_CHART_HEIGHT}`} />
          </div>
          <SkeletonText className="mt-6 text-xs w-72" />
        </LoadingRegion>
      ) : summaryQuery.isError ? (
        <QueryError error={summaryQuery.error} onRetry={() => summaryQuery.refetch()} />
      ) : data.length === 0 ? (
        <AnalysisEmpty playerId={id!}>
          No missed tactics found in your analyzed games for this range and
          tempo. Pick a wider range or another tempo.
        </AnalysisEmpty>
      ) : (
        <>
          {/* The cards above the chart; from 2xl side by side (cards 3/5,
              chart 2/5). The cards fill auto-fill columns: two at 400 px,
              four at 1280 and in the 2xl column. */}
          <div className={MOTIF_LAYOUT}>
            <div className={MOTIF_GRID}>
              {data.map((d) => (
                <MotifCard
                  key={d.motif}
                  d={d}
                  isSelected={selected === d.motif}
                  onToggle={() => setSelected(selected === d.motif ? null : d.motif)}
                />
              ))}
            </div>

            <div
              className={`rounded-lg p-4 border min-w-0 ${MOTIF_CHART_HEIGHT}`}
              style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
            >
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData} margin={{ top: 10, right: 10, left: 0, bottom: narrow ? 10 : 30 }}>
                  {/* Every name under its bar (interval 0); tilted so that
                      neighbouring names don't overlap. */}
                  <XAxis
                    dataKey="label"
                    interval={0}
                    tick={{ fill: 'var(--chart-axis)', fontSize: narrow ? 10 : 12 }}
                    angle={narrow ? -45 : -20}
                    textAnchor="end"
                    height={narrow ? 70 : 50}
                  />
                  <YAxis tick={{ fill: 'var(--chart-axis)' }} allowDecimals={false} />
                  <Tooltip
                    cursor={{ fill: 'rgba(99, 102, 241, 0.1)' }}
                    content={({ active, payload }) => {
                      const bar = payload?.[0]?.payload as (typeof chartData)[number] | undefined
                      if (!active || !bar) return null
                      return (
                        <div
                          className="w-64 p-2.5 text-xs rounded-md border shadow-lg"
                          style={{
                            background: 'var(--tooltip-bg)',
                            borderColor: 'var(--tooltip-border)',
                            color: 'var(--text-primary)',
                          }}
                        >
                          <p className="font-semibold">{bar.label}: {bar.count}</p>
                          {motifDescription(bar.motif) && (
                            <p className="mt-1"><MotifExplanation motif={bar.motif} /></p>
                          )}
                        </div>
                      )
                    }}
                  />
                  <Bar dataKey="count" radius={[4, 4, 0, 0]}>
                    {chartData.map((d) => (
                      <Cell key={d.motif} fill={d.fill} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          {selected && (
            <div>
              <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
                <h2 className="text-lg font-semibold" style={{ color: 'var(--text-primary)' }}>
                  Recent <MotifName motif={selected} />
                </h2>
                <Link
                  to={practiceHref(id!, { motif: selected })}
                  className="text-sm text-indigo-400 hover:text-indigo-300"
                >
                  Practice these →
                </Link>
              </div>
              {examplesQuery.isLoading ? (
                <LoadingRegion label="Loading..." className={EXAMPLES_GRID}>
                  {Array.from({ length: 6 }, (_, i) => <ExampleCardSkeleton key={i} />)}
                </LoadingRegion>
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
                <div className={EXAMPLES_GRID}>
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
            {plural(total, 'tactical opportunity', 'tactical opportunities')} missed across the selected range.
          </p>
        </>
      )}

      <PunishmentSection playerId={id!} range={range} timeClass={timeClass} />
    </div>
  )
}

// A motif's card. The button is laid over the card (not around it) and the
// explanation is not a control of its own: hovering the card or giving the
// button keyboard focus shows it next to the name, and the button is
// described by it (useMotifHostTip), so nothing focusable sits in the button.
function MotifCard({
  d,
  isSelected,
  onToggle,
}: {
  d: MotifSummary
  isSelected: boolean
  onToggle: () => void
}) {
  const label = motifLabel(d.motif)
  const { hostProps, anchorRef, nodes } = useMotifHostTip([d.motif], { hoverHost: true })
  return (
    <div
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
        onClick={onToggle}
        aria-pressed={isSelected}
        aria-label={`${label}: ${d.count} missed in ${d.games} game${d.games === 1 ? '' : 's'}. Show examples`}
        className="absolute inset-0 w-full h-full rounded-lg"
        {...hostProps}
      />
      <div className="pointer-events-none">
        <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>
          <span ref={anchorRef} className={nodes ? DOTTED : undefined}>{label}</span>
        </p>
        <p className="text-2xl font-bold mt-0.5" style={{ color: motifColor(d.motif) }}>
          {d.count}
        </p>
        <p className="text-xs mt-0.5" style={{ color: 'var(--text-muted)' }}>
          in {d.games} game{d.games === 1 ? '' : 's'}
          {d.blunders > 0 && ` · ${d.blunders} blunder${d.blunders === 1 ? '' : 's'}`}
        </p>
      </div>
      {nodes}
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
        <LoadingRegion label="Loading...">
          <SkeletonText className="text-sm w-full max-w-md mb-3" />
          <SkeletonCard className="p-4 mb-4">
            <SkeletonText className="text-sm w-full max-w-lg mb-2" />
            <Skeleton className="h-2.5" />
            <SkeletonText className="text-xs w-60 mt-1.5" />
          </SkeletonCard>
          <div className={TALLY_GRID}>
            {[0, 1].map((i) => (
              <SkeletonCard key={i} className="p-3">
                <SkeletonText className="text-xs w-36 mb-2" />
                <div className="space-y-2">
                  {[0, 1, 2].map((j) => (
                    <div key={j}>
                      <div className="flex justify-between gap-3 text-sm">
                        <SkeletonText className="w-28" />
                        <SkeletonText className="w-36" />
                      </div>
                      <Skeleton className="h-1.5 mt-1" />
                    </div>
                  ))}
                </div>
              </SkeletonCard>
            ))}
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

      <div className={TALLY_GRID}>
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
          <p className="text-xs px-3 pb-2 max-w-4xl" style={{ color: 'var(--text-muted)' }}>
            {data.with_motif.toLocaleString()} of the {data.opportunities.toLocaleString()} opportunities
            had a recognised tactic in the engine&apos;s line. A motif with only a few
            opportunities says little on its own; the recommendations only compare
            motifs with at least 20. Pick a motif to see where you missed it.
          </p>
          <div>
            {data.by_motif.map((r) => (
              <PunishMotifRow
                key={r.motif}
                r={r}
                isSelected={punish === r.motif}
                onToggle={() => setPunish(punish === r.motif ? null : r.motif)}
              />
            ))}
          </div>
        </div>
      )}

      <div className="flex items-center gap-3 mb-2 flex-wrap">
        <h3 className="text-base font-semibold" style={{ color: 'var(--text-primary)' }}>
          Missed opportunities{punish && <>: <MotifName motif={punish} /></>}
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
            ? <>No missed opportunities with <MotifName motif={punish}>{motifInSentence(punish)}</MotifName> in this range.</>
            : 'No missed opportunities in this range: you answered every opponent error at least partly.'}
        </p>
      ) : (
        <div className="grid grid-cols-1 gap-1.5 2xl:grid-cols-2">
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

// A motif row of "By motif in the punishing line": the whole row is the
// button, so its explanation comes from useMotifHostTip (hovering the row or
// keyboard focus on it shows it next to the name; the button is described by
// it), not from a control inside the button.
function PunishMotifRow({
  r,
  isSelected,
  onToggle,
}: {
  r: PunishTally & { motif: string }
  isSelected: boolean
  onToggle: () => void
}) {
  const { hostProps, anchorRef, nodes } = useMotifHostTip([r.motif], { hoverHost: true })
  // Below sm the counts take a second line under the name (they would
  // otherwise squeeze the name to a few letters); from sm one line, from md
  // with the outcome bar.
  return (
    <button
      type="button"
      aria-pressed={isSelected}
      onClick={onToggle}
      className={`w-full grid grid-cols-[minmax(0,1fr)_auto] sm:grid-cols-[minmax(0,1fr)_auto_auto] md:grid-cols-[minmax(0,1fr)_140px_auto_auto] gap-x-3 gap-y-0.5 items-center px-3 py-2 border-t text-left text-sm transition-colors ${
        isSelected ? '' : 'hover:bg-raised'
      }`}
      style={{
        borderColor: 'var(--border)',
        background: isSelected ? 'var(--bg-hover)' : undefined,
        boxShadow: isSelected ? 'inset 3px 0 0 var(--accent-bg)' : undefined,
      }}
      {...hostProps}
    >
      <span className="inline-flex items-center gap-2 min-w-0">
        <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ background: motifColor(r.motif) }} aria-hidden />
        <span ref={anchorRef} className={`min-w-0 ${nodes ? DOTTED : ''}`} style={{ color: motifColor(r.motif) }}>
          {motifLabel(r.motif)}
        </span>
      </span>
      <span className="hidden md:block"><OutcomeBar t={r} compact /></span>
      <span
        className="text-xs col-span-2 row-start-2 sm:col-span-1 sm:row-start-auto sm:whitespace-nowrap"
        style={{ color: 'var(--text-secondary)' }}
      >
        {r.punished}/{r.opportunities} punished · {r.partly} partly · {r.missed} missed
      </span>
      <span className="font-semibold w-12 text-right" style={{ color: 'var(--text-primary)' }}>
        {shareText(r.punished_share)}
      </span>
      {nodes}
    </button>
  )
}

/**
 * A missed opportunity, opening at the position you faced (after the
 * opponent's error). The motif names sit inside the link, so their
 * explanation comes from useMotifHostTip: hovering the names or giving the
 * link keyboard focus shows it, and the link is described by it. (`title=""`
 * on the names keeps the link's own title from showing over it.)
 */
function PunishCard({ ex, from }: { ex: PunishExample; from: string }) {
  const { hostProps, zoneProps, anchorRef, nodes } = useMotifHostTip(ex.motifs)
  return (
    <Link
      to={gameHref(ex.game_id, beforeMove(ex.ply))}
      state={{ from }}
      title="Opens at the position after your opponent's error"
      className="block rounded-lg p-3 border hover:border-indigo-500 transition-colors"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
      {...hostProps}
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
              <span ref={anchorRef} title={nodes ? '' : undefined} {...zoneProps}>
                {ex.motifs.map((m, i) => (
                  <span key={m} style={{ color: motifColor(m) }}>
                    {i > 0 && ', '}
                    <span className={motifDescription(m) ? DOTTED : undefined}>{motifLabel(m)}</span>
                  </span>
                ))}
              </span>
            </>
          )}
        </span>
        <span className="flex-shrink-0">{formatDate(ex.played_at)}</span>
      </div>
      {nodes}
    </Link>
  )
}
