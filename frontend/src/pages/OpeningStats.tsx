import { useState, useEffect, useMemo } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, Cell, LabelList,
} from 'recharts'
import {
  getOpeningStats, listGames,
  type OpeningStat, type TimeClassFilter, type TimeRange,
} from '../api/client'
import { rangeToPlayedFrom } from '../lib/timeRange'
import { useTimeClass } from '../lib/useTimeClass'
import { scoreColor, relativeDate } from '../lib/openings'
import { colorIcon } from '../lib/format'
import WdlBar from '../components/WdlBar'
import GameRow from '../components/GameRow'
import SegmentedControl from '../components/SegmentedControl'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { gameHref, useFromHere } from '../lib/gameLinks'
import { usePlayerProvider } from '../lib/usePlayerData'
import { providerName } from '../lib/provider'

const MAX_LABEL_CHARS = 30
const CHART_TOP_N = 12
const GROUP_STORAGE_KEY = 'openingStats.groupMode'

// Mirrors the Move Tree's "min games per branch" control. Default 2 so rare
// lines aren't dropped, matching OpeningTree's default.
const MIN_GAMES_OPTIONS = [1, 2, 5, 10] as const
type MinGames = typeof MIN_GAMES_OPTIONS[number]

type GroupMode = 'flat' | 'eco' | 'name'

const ECO_FAMILY_LABELS: Record<string, string> = {
  A: 'Flank Openings',
  B: 'Semi-Open Games (1.e4 …)',
  C: 'Open Games (1.e4 e5)',
  D: 'Closed Games (1.d4 d5)',
  E: 'Indian Defenses (1.d4 Nf6)',
}

function truncate(s: string, n: number): string {
  return s.length > n ? s.slice(0, n - 1) + '…' : s
}

interface Aggregate {
  games: number
  wins: number
  draws: number
  losses: number
  score_rate: number
  /** Over the merged rows that have a CPL; null when none has. */
  avg_cpl: number | null
  /** Over the rated games of all merged rows; null without any. */
  avg_opponent_rating: number | null
}

function aggregate(items: OpeningStat[]): Aggregate {
  const games = items.reduce((s, o) => s + o.games, 0)
  const wins = items.reduce((s, o) => s + o.wins, 0)
  const draws = items.reduce((s, o) => s + o.draws, 0)
  const losses = items.reduce((s, o) => s + o.losses, 0)
  const score_rate = games > 0 ? (wins + 0.5 * draws) / games : 0
  const withCpl = items.filter((o) => o.avg_cpl != null)
  const cplGames = withCpl.reduce((s, o) => s + o.games, 0)
  const totalCpl = withCpl.reduce((s, o) => s + (o.avg_cpl ?? 0) * o.games, 0)
  const avg_cpl = cplGames > 0 ? totalCpl / cplGames : null
  const ratingTotal = items.reduce((s, o) => s + (o.opponent_rating_total ?? 0), 0)
  const rated = items.reduce((s, o) => s + (o.rated_games ?? 0), 0)
  const avg_opponent_rating = rated > 0 ? ratingTotal / rated : null
  return { games, wins, draws, losses, score_rate, avg_cpl, avg_opponent_rating }
}

/** The average CPL of a row; a dash when no move of yours in those games
 * has one (e.g. games that ended before your first move). */
function Cpl({ value }: { value: number | null }) {
  return value == null ? (
    <span style={{ color: 'var(--text-muted)' }} title="No analysed move of yours in these games">
      – CPL
    </span>
  ) : (
    <span style={{ color: 'var(--text-muted)' }}>{value.toFixed(1)} CPL</span>
  )
}

function AvgOpp({ rating }: { rating: number | null }) {
  return (
    <span className="w-20 text-right" style={{ color: 'var(--text-muted)' }} title="Average opponent rating">
      {rating == null ? '–' : `avg opp ${Math.round(rating)}`}
    </span>
  )
}

const FORM_GLYPH = { up: '↑', down: '↓', flat: '→' } as const
const FORM_WORD = { up: 'up', down: 'down', flat: 'level' } as const
const FORM_COLOR = { up: 'var(--success)', down: 'var(--text-danger)', flat: 'var(--text-muted)' } as const

/** Recent form of one (unmerged) opening: the last 5 games against its overall score. */
function RecentFormArrow({ opening }: { opening: OpeningStat }) {
  const f = opening.recent_form
  if (!f) return <span className="w-4" />
  const points = Number.isInteger(f.points) ? String(f.points) : f.points.toFixed(1)
  const text =
    `Last ${f.games} games: ${points}/${f.games} (${Math.round(f.score_rate * 100)}%) vs ` +
    `${Math.round(opening.score_rate * 100)}% overall. Descriptive, not a significance test.`
  return (
    <span className="w-4 text-center font-bold" style={{ color: FORM_COLOR[f.direction] }} title={text}>
      <span aria-hidden>{FORM_GLYPH[f.direction]}</span>
      <span className="sr-only">Recent form {FORM_WORD[f.direction]}. {text}</span>
    </span>
  )
}

function buildNameGroups(rows: OpeningStat[]): Array<{ key: string; label: string; items: OpeningStat[] }> {
  const grouped = new Map<string, OpeningStat[]>()
  const singletons: OpeningStat[] = []

  const prefixCount = new Map<string, number>()
  for (const row of rows) {
    const tokens = row.opening_name.split(/\s+/)
    for (let n = 2; n <= Math.min(tokens.length, 5); n++) {
      const prefix = tokens.slice(0, n).join(' ')
      prefixCount.set(prefix, (prefixCount.get(prefix) ?? 0) + 1)
    }
  }

  for (const row of rows) {
    const tokens = row.opening_name.split(/\s+/)
    let bestPrefix: string | null = null
    for (let n = Math.min(tokens.length, 5); n >= 2; n--) {
      const prefix = tokens.slice(0, n).join(' ')
      if ((prefixCount.get(prefix) ?? 0) >= 2) {
        bestPrefix = prefix
        break
      }
    }
    if (bestPrefix) {
      if (!grouped.has(bestPrefix)) grouped.set(bestPrefix, [])
      grouped.get(bestPrefix)!.push(row)
    } else {
      singletons.push(row)
    }
  }

  const groups: Array<{ key: string; label: string; items: OpeningStat[] }> = []
  for (const [prefix, items] of grouped) {
    groups.push({ key: `name:${prefix}`, label: prefix, items })
  }
  for (const s of singletons) {
    groups.push({
      key: `single:${s.opening_name}-${s.color}-${s.eco ?? ''}`,
      label: s.opening_name,
      items: [s],
    })
  }
  groups.sort((a, b) => aggregate(b.items).games - aggregate(a.items).games)
  return groups
}

function buildEcoGroups(rows: OpeningStat[]): Array<{ key: string; label: string; items: OpeningStat[] }> {
  const byEco = new Map<string, OpeningStat[]>()
  for (const row of rows) {
    const k = row.parent_eco ?? '?'
    if (!byEco.has(k)) byEco.set(k, [])
    byEco.get(k)!.push(row)
  }
  const out: Array<{ key: string; label: string; items: OpeningStat[] }> = []
  for (const [eco, items] of byEco) {
    const label = eco === '?' ? 'Unclassified' : `${eco} — ${ECO_FAMILY_LABELS[eco] ?? eco}`
    out.push({ key: `eco:${eco}`, label, items })
  }
  out.sort((a, b) => {
    const [ak, bk] = [a.key.split(':')[1], b.key.split(':')[1]]
    if (ak === '?') return 1
    if (bk === '?') return -1
    return ak.localeCompare(bk)
  })
  return out
}

/**
 * The "Win Rates" tab of the Openings umbrella page. Lives inside the
 * Openings.tsx shell — no BackButton or h1 here; the umbrella owns those
 * and supplies the active range filter via props.
 */
export default function OpeningStats({
  playerId,
  range,
  timeClass,
}: {
  playerId: string
  range: TimeRange
  timeClass: TimeClassFilter
}) {
  // The open opening lives in the URL (?open=), so "Back" from a game
  // returns to it.
  const [params, setParams] = useSearchParams()
  const expanded = params.get('open')
  const setExpanded = (key: string | null) => {
    const next = new URLSearchParams(params)
    if (key) next.set('open', key)
    else next.delete('open')
    setParams(next, { replace: true })
  }
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set())
  const [minGames, setMinGames] = useState<MinGames>(2)
  const [groupMode, setGroupMode] = useState<GroupMode>(() => {
    const stored = localStorage.getItem(GROUP_STORAGE_KEY)
    return (stored === 'eco' || stored === 'name' || stored === 'flat') ? stored : 'flat'
  })

  useEffect(() => {
    localStorage.setItem(GROUP_STORAGE_KEY, groupMode)
  }, [groupMode])

  const query = useQuery({
    queryKey: ['openingStats', playerId, range, timeClass, minGames],
    queryFn: () => getOpeningStats(playerId, minGames, undefined, range, timeClass),
  })

  const sorted = useMemo(
    () => [...(query.data ?? [])]
      .filter((o) => o.opening_name && o.opening_name.toLowerCase() !== 'undefined')
      .sort((a, b) => b.games - a.games),
    [query.data],
  )

  const groups = useMemo(() => {
    if (groupMode === 'flat') return null
    if (groupMode === 'eco') return buildEcoGroups(sorted)
    return buildNameGroups(sorted)
  }, [sorted, groupMode])
  const provider = usePlayerProvider(playerId)

  if (query.isLoading) return <p style={{ color: 'var(--text-secondary)' }}>Loading…</p>
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />


  const chartData = sorted.slice(0, CHART_TOP_N).map((o) => ({
    ...o,
    label: `${truncate(o.opening_name, MAX_LABEL_CHARS)} ${colorIcon(o.color)}`,
    barLabel: `${o.games}g · ${Math.round(o.score_rate * 100)}%`,
  }))

  const chartHeight = Math.max(240, chartData.length * 32 + 40)

  const toggleGroup = (key: string) => {
    setExpandedGroups((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  return (
    <>
      <div className="flex items-center gap-3 mb-4 flex-wrap">
        <span className="text-xs uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
          Group
        </span>
        <GroupToggle value={groupMode} onChange={setGroupMode} />

        <span className="text-xs uppercase tracking-wide ml-3" style={{ color: 'var(--text-muted)' }}>
          Min games per branch
        </span>
        <SegmentedControl
          label="Min games per branch"
          value={minGames}
          onChange={setMinGames}
          options={MIN_GAMES_OPTIONS.map((n) => ({ value: n, label: n }))}
        />
      </div>

      {sorted.length === 0 ? (
        <AnalysisEmpty playerId={playerId}>
          {minGames > 1
            ? `No openings with at least ${minGames} analyzed games in this range and tempo. Try lowering the threshold.`
            : `No openings to show in this range and tempo: either no analyzed games there, or ${provider ? providerName(provider) : 'the source'} didn't tag the openings.`}
        </AnalysisEmpty>
      ) : (
      <>
      <div
        className="rounded-lg p-4 mb-6 border"
        style={{
          background: 'var(--bg-card)',
          borderColor: 'var(--border)',
          height: chartHeight,
        }}
      >
        <ResponsiveContainer width="100%" height="100%">
          <BarChart
            data={chartData}
            layout="vertical"
            margin={{ top: 8, right: 60, left: 4, bottom: 12 }}
          >
            <XAxis
              type="number"
              domain={[0, 1]}
              tickFormatter={(v) => `${Math.round(v * 100)}%`}
              tick={{ fill: 'var(--chart-axis)' }}
            />
            <YAxis
              type="category"
              dataKey="label"
              width={220}
              tick={{ fill: 'var(--chart-axis)', fontSize: 11 }}
              interval={0}
            />
            <Tooltip
              contentStyle={{
                background: 'var(--tooltip-bg)',
                border: '1px solid var(--tooltip-border)',
                color: 'var(--text-primary)',
              }}
              formatter={(_v, _name, item) => {
                const o = item?.payload as OpeningStat | undefined
                if (!o) return [`${Math.round(Number(_v) * 100)}%`, 'Score']
                return [
                  `${Math.round(o.score_rate * 100)}% · ${o.games}g (+${o.wins} =${o.draws} -${o.losses}) · ${o.avg_cpl ?? '–'} CPL`,
                  o.opening_name,
                ]
              }}
            />
            {/* A score of 0 keeps a sliver of a bar, so its label shows
                and it doesn't read as missing data. */}
            <Bar dataKey="score_rate" radius={[0, 4, 4, 0]} minPointSize={3}>
              {chartData.map((entry, i) => (
                <Cell
                  key={i}
                  fill={
                    entry.score_rate >= 0.6
                      ? '#22c55e'
                      : entry.score_rate >= 0.4
                        ? '#eab308'
                        : '#ef4444'
                  }
                />
              ))}
              <LabelList
                dataKey="barLabel"
                position="right"
                style={{
                  fill: 'var(--text-primary)',
                  fontSize: 11,
                  fontWeight: 600,
                }}
              />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>

      <div className="space-y-1.5">
        {groups === null
          ? sorted.map((o) => (
              <OpeningRow
                key={`${o.opening_name}-${o.color}-${o.eco ?? ''}`}
                opening={o}
                isOpen={expanded === `${o.opening_name}-${o.color}-${o.eco ?? ''}`}
                onToggle={() =>
                  setExpanded(
                    expanded === `${o.opening_name}-${o.color}-${o.eco ?? ''}`
                      ? null
                      : `${o.opening_name}-${o.color}-${o.eco ?? ''}`,
                  )
                }
                playerId={playerId}
                range={range}
              />
            ))
          : groups.map((g) => (
              <GroupBlock
                key={g.key}
                label={g.label}
                items={g.items}
                isOpen={
                  expandedGroups.has(g.key)
                  || g.items.some((o) => `${o.opening_name}-${o.color}-${o.eco ?? ''}` === expanded)
                }
                onToggle={() => toggleGroup(g.key)}
                expandedRowKey={expanded}
                setExpandedRowKey={setExpanded}
                playerId={playerId}
                range={range}
              />
            ))}
      </div>
      </>
      )}
    </>
  )
}

function GroupToggle({ value, onChange }: { value: GroupMode; onChange: (v: GroupMode) => void }) {
  return (
    <SegmentedControl
      label="Group openings"
      value={value}
      onChange={onChange}
      options={[
        { value: 'flat', label: 'Flat' },
        { value: 'eco', label: 'ECO' },
        { value: 'name', label: 'Name' },
      ]}
    />
  )
}

function OpeningRow({
  opening,
  isOpen,
  onToggle,
  playerId,
  range,
  depth = 0,
}: {
  opening: OpeningStat
  isOpen: boolean
  onToggle: () => void
  playerId: string
  range: TimeRange
  depth?: number
}) {
  return (
    <div
      className="rounded-lg border"
      style={{
        background: 'var(--bg-card)',
        borderColor: 'var(--border)',
        marginLeft: depth * 12,
      }}
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={isOpen}
        className="w-full p-3 flex items-center justify-between text-left hover:opacity-90"
      >
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-lg" aria-hidden>{colorIcon(opening.color)}</span>
          <div className="min-w-0">
            <span className="text-sm truncate" style={{ color: 'var(--text-primary)' }}>
              {opening.opening_name}
            </span>
            <span className="text-xs ml-2" style={{ color: 'var(--text-secondary)' }}>
              as {opening.color === 'white' ? 'White' : 'Black'}
            </span>
            {opening.eco && (
              <span className="text-xs ml-2" style={{ color: 'var(--text-muted)' }}>
                {opening.eco}
              </span>
            )}
          </div>
        </div>
        <div className="flex items-center gap-4 text-sm">
          <span style={{ color: 'var(--text-muted)' }}>{opening.games} games</span>
          <Cpl value={opening.avg_cpl} />
          <AvgOpp rating={opening.avg_opponent_rating} />
          <WdlBar wins={opening.wins} draws={opening.draws} losses={opening.losses} />
          <span className={`font-bold w-12 text-right ${scoreColor(opening.score_rate)}`}>
            {Math.round(opening.score_rate * 100)}%
          </span>
          <RecentFormArrow opening={opening} />
          <span className="text-xs w-16 text-right" style={{ color: 'var(--text-muted)' }}>
            {relativeDate(opening.last_played_at)}
          </span>
          <span className="w-5 text-center" style={{ color: 'var(--text-muted)' }} aria-hidden>
            {isOpen ? '▴' : '▾'}
          </span>
        </div>
      </button>
      {isOpen && (
        <OpeningGames
          playerId={playerId}
          opening={opening}
          range={range}
        />
      )}
    </div>
  )
}

function GroupBlock({
  label,
  items,
  isOpen,
  onToggle,
  expandedRowKey,
  setExpandedRowKey,
  playerId,
  range,
}: {
  label: string
  items: OpeningStat[]
  isOpen: boolean
  onToggle: () => void
  expandedRowKey: string | null
  setExpandedRowKey: (k: string | null) => void
  playerId: string
  range: TimeRange
}) {
  const agg = aggregate(items)
  if (items.length === 1) {
    const o = items[0]
    const key = `${o.opening_name}-${o.color}-${o.eco ?? ''}`
    return (
      <OpeningRow
        opening={o}
        isOpen={expandedRowKey === key}
        onToggle={() => setExpandedRowKey(expandedRowKey === key ? null : key)}
        playerId={playerId}
        range={range}
      />
    )
  }

  return (
    <div
      className="rounded-lg border"
      style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={isOpen}
        className="w-full p-3 flex items-center justify-between text-left hover:opacity-90"
      >
        <div className="flex items-center gap-2 min-w-0">
          <span className="w-5 text-center" style={{ color: 'var(--text-muted)' }} aria-hidden>
            {isOpen ? '▾' : '▸'}
          </span>
          <span className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>
            {label}
          </span>
          <span className="text-xs" style={{ color: 'var(--text-muted)' }}>
            ({items.length} openings)
          </span>
        </div>
        <div className="flex items-center gap-4 text-sm">
          <span style={{ color: 'var(--text-muted)' }}>{agg.games} games</span>
          <Cpl value={agg.avg_cpl} />
          <AvgOpp rating={agg.avg_opponent_rating} />
          <WdlBar wins={agg.wins} draws={agg.draws} losses={agg.losses} />
          <span className={`font-bold w-12 text-right ${scoreColor(agg.score_rate)}`}>
            {Math.round(agg.score_rate * 100)}%
          </span>
          {/* No recent-form arrow on a merged group: it describes one opening. */}
          <span className="w-4" />
          <span className="w-16" />
          <span className="w-5" />
        </div>
      </button>
      {isOpen && (
        <div className="px-2 pb-2 space-y-1.5 border-t pt-2" style={{ borderColor: 'var(--border)' }}>
          {items.map((o) => {
            const key = `${o.opening_name}-${o.color}-${o.eco ?? ''}`
            return (
              <OpeningRow
                key={key}
                opening={o}
                isOpen={expandedRowKey === key}
                onToggle={() => setExpandedRowKey(expandedRowKey === key ? null : key)}
                playerId={playerId}
                range={range}
                depth={1}
              />
            )
          })}
        </div>
      )}
    </div>
  )
}

function OpeningGames({
  playerId,
  opening,
  range,
}: {
  playerId: string
  opening: OpeningStat
  range: TimeRange
}) {
  const [timeClass] = useTimeClass()
  const from = useFromHere()
  const q = useQuery({
    queryKey: ['games', playerId, 'opening', opening.opening_name, opening.color, range, timeClass],
    queryFn: () =>
      listGames(playerId, {
        opening_name: opening.opening_name,
        user_color: opening.color,
        analyzed: true,
        played_from: rangeToPlayedFrom(range),
        time_class: timeClass === 'all' ? undefined : timeClass,
        limit: 100,
      }),
    enabled: true,
  })

  if (q.isLoading) {
    return (
      <div className="px-3 pb-3 text-xs" style={{ color: 'var(--text-muted)' }}>
        Loading games…
      </div>
    )
  }
  if (q.isError) {
    return (
      <QueryError
        compact
        message="Could not load these games."
        error={q.error}
        onRetry={() => q.refetch()}
      />
    )
  }

  const games = q.data?.games ?? []
  if (games.length === 0) {
    return (
      <div className="px-3 pb-3 text-xs" style={{ color: 'var(--text-muted)' }}>
        No matching games found.
      </div>
    )
  }

  return (
    <div className="px-3 pb-3 space-y-1 border-t pt-2" style={{ borderColor: 'var(--border)' }}>
      {games.map((g) => {
        return (
          <GameRow
            key={g.id}
            variant="compact"
            to={gameHref(g.id, 'opening')}
            from={from}
            title="Opens at your first error in the opening, or where the opening ends"
            userColor={g.user_color}
            result={g.user_result}
            playedAt={g.played_at}
            players={`${g.white_username} vs ${g.black_username}`}
            aside={g.accuracy != null && g.avg_cpl != null && (
              <>
                <span style={{ color: 'var(--text-muted)' }}>
                  {g.accuracy.toFixed(1)}% acc
                </span>
                <span style={{ color: 'var(--text-muted)' }}>
                  {g.avg_cpl.toFixed(1)} CPL
                </span>
              </>
            )}
          />
        )
      })}
    </div>
  )
}
