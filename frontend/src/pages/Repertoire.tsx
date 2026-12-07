import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Chessboard } from 'react-chessboard'
import {
  clearRepertoire, deleteRepertoireMove, getRepertoire, setRepertoireMove,
  type RepertoireColor, type RepertoireEntry, type RepertoireTally, type RepertoireTotals,
  type TimeClassFilter, type TimeRange,
} from '../api/client'
import FilterGroup from '../components/FilterGroup'
import QueryError from '../components/QueryError'
import ResultBadge from '../components/ResultBadge'
import SegmentedControl from '../components/SegmentedControl'
import { LoadingRegion, Skeleton, SkeletonCard, SkeletonText } from '../components/Skeleton'
import { fenKey } from '../lib/chessMoves'
import { formatDate, plural } from '../lib/format'
import { gameHref, useFromHere } from '../lib/gameLinks'
import { entryLabel, entryText, sansToUcis, scorePercent, shareText } from '../lib/repertoire'
import RepertoireEditor from './RepertoireEditor'

// The "Repertoire" view of the Openings page: the moves you intend to play
// (one per position and colour), where your games left them, and a board to
// add moves you have never played. The rules (lines from the start, the
// report) are in the backend's analytics/repertoire.py. Selections are in
// the URL: ?color=, ?pos= (the open position), ?line= and ?at= (the board).

const FOCUS =
  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]'
const BUTTON = `px-2.5 py-1 rounded border text-xs transition-colors hover:border-indigo-500 disabled:opacity-50 disabled:hover:border-[var(--border)] ${FOCUS}`
const BUTTON_STYLE = { borderColor: 'var(--border)', color: 'var(--text-secondary)', background: 'var(--bg-card)' }
const CARD_STYLE = { background: 'var(--bg-card)', borderColor: 'var(--border)' }

export default function Repertoire({
  playerId,
  range,
  timeClass,
  onShowTree,
}: {
  playerId: string
  range: TimeRange
  timeClass: TimeClassFilter
  /** Switch the page to the move tree (same colour). */
  onShowTree: () => void
}) {
  const [params, setParams] = useSearchParams()
  const color: RepertoireColor = params.get('color') === 'black' ? 'black' : 'white'
  const openKey = params.get('pos')
  const line = useMemo(
    () => (params.get('line') ?? '').split(',').filter((m) => /^[a-h][1-8][a-h][1-8][qrbn]?$/.test(m)),
    [params],
  )
  const atParam = Number.parseInt(params.get('at') ?? '', 10)
  const at = Number.isFinite(atParam) && atParam >= 0 ? Math.min(atParam, line.length) : line.length
  const update = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(changes)) {
      if (v === null || v === '') next.delete(k)
      else next.set(k, v)
    }
    setParams(next, { replace: true })
  }
  const setColor = (c: RepertoireColor) => update({ color: c, pos: null })
  const navigate = (l: string[], a: number) =>
    update({ line: l.join(','), at: a === l.length ? null : String(a) })

  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['repertoire', playerId, color, 'report', range, timeClass],
    queryFn: () => getRepertoire(playerId, color, { range, timeClass }),
  })
  const entries = useMemo(() => query.data?.entries ?? [], [query.data])
  const byKey = useMemo(() => new Map(entries.map((e) => [e.fen_key, e])), [entries])

  const [announcement, setAnnouncement] = useState('')
  const [error, setError] = useState<string | null>(null)
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['repertoire', playerId] })

  const setMove = useMutation({
    mutationFn: (v: { fen: string; uci: string }) =>
      setRepertoireMove(playerId, { color, fen_key: fenKey(v.fen), move_uci: v.uci }),
    onSettled: refresh,
  })
  const onSet = async (fen: string, uci: string, label: string): Promise<boolean> => {
    try {
      const { replaced } = await setMove.mutateAsync({ fen, uci })
      setError(null)
      setAnnouncement(replaced
        ? `${label} is now your repertoire move here, instead of ${replaced.san}.`
        : `${label} added to your repertoire.`)
      return true
    } catch (e) {
      setError(`Could not change your repertoire: ${(e as Error).message}`)
      return false
    }
  }
  const remove = useMutation({
    mutationFn: (v: { entry: RepertoireEntry; label: string }) => deleteRepertoireMove(playerId, v.entry.id),
    onSuccess: (_, v) => {
      setError(null)
      setAnnouncement(`${v.label} removed from your repertoire.`)
    },
    onError: (e) => setError(`Could not change your repertoire: ${e.message}`),
    onSettled: refresh,
  })
  const onRemove = (entry: RepertoireEntry, label: string) => remove.mutate({ entry, label })
  const busy = setMove.isPending || remove.isPending

  const showOnBoard = (entry: RepertoireEntry) => {
    if (!entry.path) return
    const ucis = sansToUcis(entry.path)
    navigate(ucis, ucis.length)
    setAnnouncement(`The board shows the position of ${entryText(entry)}.`)
    document.getElementById('repertoire-board')?.scrollIntoView({ block: 'nearest' })
  }

  const colorName = color === 'white' ? 'White' : 'Black'
  const lines = entries.filter((e) => e.path !== null)
  const loose = entries.filter((e) => e.path === null)
  const children = useMemo(() => {
    const map = new Map<string | null, RepertoireEntry[]>()
    for (const e of entries) {
      if (e.path === null) continue
      const list = map.get(e.parent) ?? []
      list.push(e)
      map.set(e.parent, list)
    }
    // Most reached first, then the order of the moves.
    for (const list of map.values()) {
      list.sort((a, b) => (b.report?.reached ?? 0) - (a.report?.reached ?? 0) || a.san.localeCompare(b.san))
    }
    return map
  }, [entries])

  const rowProps = {
    openKey,
    onToggle: (key: string) => update({ pos: openKey === key ? null : key }),
    onShowOnBoard: showOnBoard,
    onRemove,
    busy,
  }

  return (
    <div>
      <div className="filter-row mb-3 text-sm">
        <FilterGroup label="You play">
          <SegmentedControl
            label="Repertoire colour"
            value={color}
            onChange={setColor}
            options={[
              { value: 'white', label: '♔ White' },
              { value: 'black', label: '♚ Black' },
            ]}
          />
        </FilterGroup>
        {entries.length > 0 && (
          <ClearRepertoire
            playerId={playerId}
            color={color}
            count={entries.length}
            onDone={(n) => {
              setAnnouncement(`Removed ${plural(n, 'move')} from your ${colorName} repertoire.`)
              void refresh()
            }}
          />
        )}
      </div>

      <div role="status" aria-live="polite" className="sr-only">{announcement}</div>
      {error && <p role="alert" className="text-sm mb-2" style={{ color: 'var(--text-danger)' }}>{error}</p>}

      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_minmax(0,22rem)] 2xl:grid-cols-[minmax(0,1fr)_minmax(0,26rem)] gap-4 items-start">
        <div className="min-w-0 space-y-4">
          {query.isLoading ? (
            <RepertoireSkeleton />
          ) : query.isError ? (
            <QueryError error={query.error} onRetry={() => query.refetch()} />
          ) : entries.length === 0 ? (
            <EmptyRepertoire colorName={colorName} onShowTree={onShowTree} />
          ) : (
            <>
              {query.data?.totals && (
                <Summary
                  totals={query.data.totals}
                  colorName={colorName}
                  maxPly={query.data.report_max_ply}
                  byKey={byKey}
                  onOpen={(key) => {
                    update({ pos: key })
                    document.getElementById(`rep-${key}`)?.scrollIntoView({ block: 'nearest' })
                  }}
                />
              )}
              {lines.length > 0 && (
                <section aria-labelledby="rep-lines">
                  <h2 id="rep-lines" className="text-base font-semibold mb-2" style={{ color: 'var(--text-primary)' }}>
                    Your lines as {colorName}
                  </h2>
                  <div className="space-y-1">
                    {(children.get(null) ?? []).map((e) => (
                      <EntryBranch key={e.id} entry={e} tree={children} depth={0} {...rowProps} />
                    ))}
                  </div>
                </section>
              )}
              {loose.length > 0 && (
                <section aria-labelledby="rep-loose">
                  <h2 id="rep-loose" className="text-base font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>
                    Not connected to the start
                  </h2>
                  <p className="text-xs mb-2 max-w-4xl" style={{ color: 'var(--text-muted)' }}>
                    Positions with a move of yours that none of your lines above leads to: a move
                    of yours earlier in the line is missing or was replaced.
                  </p>
                  <div className="space-y-1">
                    {loose.map((e) => (
                      <EntryRow key={e.id} entry={e} board {...rowProps} />
                    ))}
                  </div>
                </section>
              )}
            </>
          )}
        </div>

        <section id="repertoire-board" aria-labelledby="rep-board"
          className="min-w-0 rounded border p-3 lg:sticky lg:top-4" style={CARD_STYLE}>
          <h2 id="rep-board" className="text-base font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>
            Add moves on the board
          </h2>
          <p className="text-xs mb-2" style={{ color: 'var(--text-muted)' }}>
            Play from the start, by dragging or clicking a piece and then its square. A move
            for {colorName} becomes your move in that position; a move for{' '}
            {color === 'white' ? 'Black' : 'White'} just goes on.
          </p>
          <RepertoireEditor
            color={color}
            entries={byKey}
            line={line}
            at={at}
            onNavigate={navigate}
            onSet={onSet}
            onRemove={onRemove}
            busy={busy || query.isLoading}
            announce={setAnnouncement}
          />
        </section>
      </div>
    </div>
  )
}

/** The repertoire while it loads: the summary, the heading of your lines and
 * a few of its rows (the board beside it needs no data). */
function RepertoireSkeleton() {
  const depths = [0, 1, 2, 2, 1, 0, 1]
  return (
    <LoadingRegion label="Loading…" className="space-y-4">
      <SkeletonCard className="rounded p-3 text-sm">
        <SkeletonText className="w-80 max-w-full" />
        <div className="mt-1 space-y-0.5">
          <SkeletonText className="w-56" />
          <SkeletonText className="w-48" />
        </div>
      </SkeletonCard>
      <div>
        <SkeletonText className="text-base font-semibold w-44 mb-2" />
        <div className="space-y-1">
          {depths.map((depth, i) => (
            <div key={i} style={{ paddingLeft: depth * 16 }}>
              <SkeletonCard className="rounded px-3 py-2 text-sm flex items-center gap-x-3">
                <SkeletonText className="w-16" />
                <SkeletonText className="text-xs w-48" />
                <Skeleton className="ml-auto h-[26px] w-28 rounded" />
              </SkeletonCard>
            </div>
          ))}
        </div>
      </div>
    </LoadingRegion>
  )
}

function EmptyRepertoire({ colorName, onShowTree }: { colorName: string; onShowTree: () => void }) {
  return (
    <div className="rounded border p-4 text-sm space-y-2 max-w-4xl" style={{ ...CARD_STYLE, color: 'var(--text-secondary)' }}>
      <p style={{ color: 'var(--text-primary)' }}>
        Your {colorName} repertoire is empty.
      </p>
      <p>
        A repertoire is the move you intend to play in each position. Once it has moves, this
        view shows how often your games followed them, where they left them, with which moves,
        and how those games went.
      </p>
      <p>To start:</p>
      <ul className="list-disc pl-5 space-y-1">
        <li>
          In the{' '}
          <button type="button" onClick={onShowTree} className={`underline text-indigo-400 hover:text-indigo-300 ${FOCUS}`}>
            Move Tree
          </button>
          , mark one of your moves as your move in that position, with the star
          button <span aria-hidden>(☆)</span> beside it;
        </li>
        <li>or play moves on the board here, including moves you have never played in a game.</li>
      </ul>
    </div>
  )
}

function Summary({
  totals,
  colorName,
  maxPly,
  byKey,
  onOpen,
}: {
  totals: RepertoireTotals
  colorName: string
  maxPly: number
  byKey: Map<string, RepertoireEntry>
  onOpen: (key: string) => void
}) {
  return (
    <section aria-labelledby="rep-summary" className="rounded border p-3 text-sm" style={CARD_STYLE}>
      <h2 id="rep-summary" className="sr-only">Summary</h2>
      {totals.games === 0 ? (
        <p style={{ color: 'var(--text-secondary)' }}>
          No games as {colorName} in this range and tempo.
        </p>
      ) : totals.reached === 0 ? (
        <p style={{ color: 'var(--text-secondary)' }}>
          None of your {plural(totals.games, `game as ${colorName}`, `games as ${colorName}`)} in this
          range and tempo reached a position of your repertoire.
        </p>
      ) : (
        <>
          <p style={{ color: 'var(--text-primary)' }}>
            {shareText(totals.reached, totals.games)} of your games as {colorName} reached your
            repertoire.
          </p>
          <ul className="mt-1 space-y-0.5" style={{ color: 'var(--text-secondary)' }}>
            <li>
              Followed it as far as it goes: <strong>{shareText(totals.followed, totals.reached)}</strong>
            </li>
            <li>
              Left it at some point: <strong>{shareText(totals.left, totals.reached)}</strong>
            </li>
          </ul>
        </>
      )}
      {totals.top_leaves.length > 0 && (
        <div className="mt-3">
          <h3 className="text-sm font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>
            Where your games leave most
          </h3>
          <ol className="space-y-1">
            {totals.top_leaves.map((t) => {
              const entry = byKey.get(t.fen_key)
              if (!entry) return null
              const alts = entry.report?.alternatives ?? []
              return (
                <li key={t.fen_key} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                  <button type="button" onClick={() => onOpen(t.fen_key)}
                    className={`font-mono text-indigo-400 hover:text-indigo-300 underline-offset-2 hover:underline rounded-sm ${FOCUS}`}
                    aria-label={`Show ${entryText(entry)}: left in ${t.left} of ${t.reached} games`}>
                    {entryText(entry)}
                  </button>
                  <span style={{ color: 'var(--text-secondary)' }}>
                    left in {shareText(t.left, t.reached)} games
                    {alts.length > 0 && (
                      <>, mostly with <span className="font-mono">{alts[0].san}</span> ({alts[0].games})</>
                    )}
                  </span>
                </li>
              )
            })}
          </ol>
        </div>
      )}
      <p className="mt-3 text-xs" style={{ color: 'var(--text-muted)' }}>
        Counts every imported game in the range and tempo, analysed or not, up to move {Math.ceil(maxPly / 2)},
        so the numbers can differ from the Move Tree (analysed games only). A game counts as leaving
        once, at the first position where you played another move, and is not counted at your
        positions after that; a position reached by another move order counts too. Leaving is
        neither good nor bad by itself: compare the scores.
      </p>
    </section>
  )
}

interface RowProps {
  openKey: string | null
  onToggle: (key: string) => void
  onShowOnBoard: (entry: RepertoireEntry) => void
  onRemove: (entry: RepertoireEntry, label: string) => void
  busy: boolean
}

function EntryBranch({
  entry,
  tree,
  depth,
  ...row
}: RowProps & {
  entry: RepertoireEntry
  /** Connected entries by the entry their line comes from (null: the first). */
  tree: Map<string | null, RepertoireEntry[]>
  depth: number
}) {
  const kids = tree.get(entry.fen_key) ?? []
  return (
    <div className={depth > 0 ? 'pl-3 sm:pl-5' : ''}>
      <EntryRow entry={entry} {...row} />
      {kids.length > 0 && (
        <div className="mt-1 space-y-1">
          {kids.map((k) => (
            <EntryBranch key={k.id} entry={k} tree={tree} depth={depth + 1} {...row} />
          ))}
        </div>
      )}
    </div>
  )
}

function tallyText(t: RepertoireTally): string {
  return `${plural(t.games, 'game')}, score ${scorePercent(t)}`
}

function EntryRow({
  entry,
  board = false,
  openKey,
  onToggle,
  onShowOnBoard,
  onRemove,
  busy,
}: RowProps & { entry: RepertoireEntry; board?: boolean }) {
  const from = useFromHere()
  const open = openKey === entry.fen_key
  const report = entry.report
  const { before, mine } = entryLabel(entry)
  const text = entryText(entry)
  const detailsId = `rep-details-${entry.id}`
  return (
    <div id={`rep-${entry.fen_key}`} className="@container rounded border px-3 py-2 text-sm scroll-mt-4"
      style={{ ...CARD_STYLE, borderColor: open ? '#6366f1' : 'var(--border)' }}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {board && (
          <div className="w-24 shrink-0 aspect-square" aria-label={`Position before your move ${entry.san}`} role="img">
            <Chessboard options={{ position: entry.fen, boardOrientation: entry.color, allowDragging: false, showNotation: false }} />
          </div>
        )}
        <span className="font-mono min-w-0" style={{ color: 'var(--text-primary)' }}>
          {before && <span style={{ color: 'var(--text-secondary)' }}>{before} </span>}
          <span className="font-semibold"><span aria-hidden>★ </span>{mine}</span>
        </span>
        {report && (
          <span className="text-xs min-w-0" style={{ color: 'var(--text-secondary)' }}>
            {report.reached === 0
              ? 'no game got here without leaving your repertoire first'
              : <>
                  {plural(report.reached, 'game')} here · followed {report.followed.games} · left {report.left}
                </>}
          </span>
        )}
        <span className="ml-auto flex flex-wrap gap-1.5">
          {report && report.reached > 0 && (
            <button type="button" onClick={() => onToggle(entry.fen_key)} aria-expanded={open}
              aria-controls={open ? detailsId : undefined} className={BUTTON} style={BUTTON_STYLE}
              aria-label={`Details of ${text}`}>
              Details
            </button>
          )}
          {entry.path && (
            <button type="button" onClick={() => onShowOnBoard(entry)} className={BUTTON} style={BUTTON_STYLE}
              aria-label={`Show ${text} on the board`}>
              On board
            </button>
          )}
          <button type="button" onClick={() => onRemove(entry, text)} disabled={busy}
            className={BUTTON} style={BUTTON_STYLE} aria-label={`Remove ${text} from your repertoire`}>
            Remove
          </button>
        </span>
      </div>
      {open && report && (
        <div id={detailsId} className="mt-2 space-y-2" style={{ color: 'var(--text-secondary)' }}>
          <p>
            <span className="font-mono" style={{ color: 'var(--text-primary)' }}>{entry.san}</span> (your
            move): {tallyText(report.followed)}
            {report.followed.games > 0 && ` (${report.followed.wins}W ${report.followed.draws}D ${report.followed.losses}L)`}
          </p>
          {report.alternatives.length === 0 ? (
            <p>Every game that reached this position played your move.</p>
          ) : (
            <ul className="space-y-2">
              {report.alternatives.map((a) => (
                <li key={a.uci}>
                  <p>
                    <span aria-hidden style={{ color: 'var(--warning)' }}>↳ </span>
                    <span className="font-mono" style={{ color: 'var(--text-primary)' }}>{a.san}</span> instead:{' '}
                    {tallyText(a)} ({a.wins}W {a.draws}D {a.losses}L)
                  </p>
                  <ul className="mt-0.5 pl-4 space-y-0.5 text-xs">
                    {a.recent.map((g) => (
                      <li key={g.game_id}>
                        <Link to={gameHref(g.game_id, g.ply)} state={{ from }}
                          className={`inline-flex flex-wrap gap-x-1.5 items-baseline text-indigo-400 hover:text-indigo-300 rounded-sm ${FOCUS}`}>
                          <span>{formatDate(g.played_at)}</span>
                          <span className="min-w-0 [overflow-wrap:anywhere]">vs {g.opponent}</span>
                          <ResultBadge result={g.result} />
                          <span>· move {Math.ceil(g.ply / 2)}</span>
                        </Link>
                      </li>
                    ))}
                  </ul>
                  {a.games > a.recent.length && (
                    <p className="pl-4 text-xs" style={{ color: 'var(--text-muted)' }}>
                      Showing the most recent {a.recent.length} of these {a.games} games.
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}

function ClearRepertoire({
  playerId,
  color,
  count,
  onDone,
}: {
  playerId: string
  color: RepertoireColor
  count: number
  onDone: (deleted: number) => void
}) {
  const [confirming, setConfirming] = useState(false)
  const colorName = color === 'white' ? 'White' : 'Black'
  const clear = useMutation({
    mutationFn: () => clearRepertoire(playerId, color),
    onSuccess: (r) => {
      setConfirming(false)
      onDone(r.deleted)
    },
  })
  return (
    <div className="sm:ml-auto min-w-0">
      {!confirming ? (
        <button type="button" onClick={() => setConfirming(true)}
          className={BUTTON} style={BUTTON_STYLE}>
          Clear {colorName} repertoire…
        </button>
      ) : (
        <div role="group" aria-label={`Clear your ${colorName} repertoire`}
          onKeyDown={(e) => { if (e.key === 'Escape' && !clear.isPending) setConfirming(false) }}
          className="rounded border p-2 text-xs max-w-md" style={{ borderColor: 'var(--danger)' }}>
          <p style={{ color: 'var(--text-primary)' }}>
            Remove all {plural(count, 'move')} of your {colorName} repertoire? Your games, notes and
            the other colour's repertoire stay. This can't be undone.
          </p>
          {clear.isError && (
            <p role="alert" className="mt-1" style={{ color: 'var(--text-danger)' }}>
              Could not clear it: {clear.error.message}
            </p>
          )}
          <div className="mt-1.5 flex gap-2 flex-wrap">
            <button type="button" onClick={() => clear.mutate()} disabled={clear.isPending}
              className={`px-2 py-1 border rounded disabled:opacity-40 transition-colors ${FOCUS}`}
              style={{ borderColor: 'var(--danger)', color: 'var(--text-danger)' }}>
              {clear.isPending ? 'Removing…' : `Remove all ${colorName} moves`}
            </button>
            <button type="button" onClick={() => setConfirming(false)} disabled={clear.isPending}
              className={BUTTON} style={BUTTON_STYLE} autoFocus>
              Keep them
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
