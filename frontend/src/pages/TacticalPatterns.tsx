import { useParams, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, Cell,
} from 'recharts'
import {
  getMotifs, getMotifExamples,
  type MotifSummary,
} from '../api/client'
import BackButton from '../components/BackButton'
import RangeTempoFilters from '../components/RangeTempoFilters'
import InfoTip from '../components/InfoTip'
import ExampleCard from '../components/ExampleCard'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { motifColor } from '../lib/palette'
import { useTimeRange } from '../lib/useTimeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { beforeMove, gameHref, useFromHere } from '../lib/gameLinks'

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
  trapped_piece: 'Engine could have captured an enemy piece that had no safe square to escape to. You played something else.',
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
              <h2 className="text-lg font-semibold mb-3" style={{ color: 'var(--text-primary)' }}>
                Recent {MOTIF_LABEL[selected] ?? selected}
              </h2>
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
    </div>
  )
}
