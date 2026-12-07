import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Chessboard } from 'react-chessboard'
import {
  deleteRepertoireMove, getOpeningTree, getRepertoire, setRepertoireMove,
  type RepertoireColor, type RepertoireEntry, type TimeClassFilter, type TimeRange,
} from '../api/client'
import type { OpeningTreeNode } from '../api/client'
import { START_FEN_KEY, keyFen, sanToUci } from '../lib/chessMoves'
import { scoreColor } from '../lib/openings'
import WdlBar from '../components/WdlBar'
import SegmentedControl from '../components/SegmentedControl'
import FilterGroup from '../components/FilterGroup'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
import { LoadingRegion, Skeleton, SkeletonCard, SkeletonText } from '../components/Skeleton'
import { withScope } from '../lib/gameLinks'

const MIN_VISITS_OPTIONS = [1, 2, 5, 10] as const
type MinVisits = typeof MIN_VISITS_OPTIONS[number]

type ColorFilter = 'all' | 'white' | 'black'

/**
 * The "Move Tree" tab of the Openings umbrella page. The umbrella owns the
 * page header and range filter — this component just renders the tree.
 */
export default function OpeningTree({
  playerId,
  range,
  timeClass,
}: {
  playerId: string
  range: TimeRange
  timeClass: TimeClassFilter
}) {
  // Default is 2 so rare lines aren't pruned out of existence. 5 (the old
  // default) hid a lot of openings the user actually played, making the tree
  // look incomplete.
  const [minVisits, setMinVisits] = useState<MinVisits>(2)
  // Color filter narrows the tree to games where the user played that
  // colour. Default is 'white' because the tree is only really meaningful
  // when looking at one repertoire at a time — in 'all' mode the same node
  // can represent the user's own move (in same-color games) or the
  // opponent's (in opposite-color games), making CPL ambiguous.
  // Colour and selected node live in the URL (?color=, ?node=), so "Back"
  // from the game list returns to the same node.
  const [params, setParams] = useSearchParams()
  const rawColor = params.get('color')
  const colorFilter: ColorFilter = rawColor === 'all' || rawColor === 'black' ? rawColor : 'white'
  const selectedKey = params.get('node')
  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }
  const setColorFilter = (c: ColorFilter) => {
    const next = new URLSearchParams(params)
    next.set('color', c)
    next.delete('node')  // the node belongs to the other colour's tree
    setParams(next, { replace: true })
  }
  const selectNode = (key: string | null) => setParam('node', key)

  const query = useQuery({
    queryKey: ['openingTree', playerId, range, timeClass, minVisits, colorFilter],
    queryFn: () =>
      getOpeningTree(
        playerId,
        minVisits,
        24,
        range,
        colorFilter === 'all' ? undefined : colorFilter,
        timeClass,
      ),
  })

  // The repertoire of the colour in view (entries only): marks on the
  // player's moves, and the toggle that sets or removes one. Not cached by
  // the backend, so a change shows at once.
  const queryClient = useQueryClient()
  const repColor: RepertoireColor | null = colorFilter === 'all' ? null : colorFilter
  const repertoire = useQuery({
    queryKey: ['repertoire', playerId, repColor, 'entries'],
    queryFn: () => getRepertoire(playerId, repColor ?? 'white', { report: false }),
    enabled: repColor !== null,
  })
  const repByKey = useMemo(
    () => new Map((repertoire.data?.entries ?? []).map((e) => [e.fen_key, e])),
    [repertoire.data],
  )
  const [announcement, setAnnouncement] = useState('')
  const [markError, setMarkError] = useState<string | null>(null)
  const mark = useMutation({
    mutationFn: async (action: MarkAction): Promise<string> => {
      if (action.kind === 'unset') {
        await deleteRepertoireMove(playerId, action.entry.id)
        return `${action.label} is no longer your repertoire move.`
      }
      const uci = sanToUci(keyFen(action.parentKey), action.san)
      if (!uci || !repColor) throw new Error(`${action.label} can't be marked here.`)
      const { replaced } = await setRepertoireMove(playerId, {
        color: repColor, fen_key: action.parentKey, move_uci: uci,
      })
      return replaced
        ? `${action.label} is now your repertoire move here, instead of ${replaced.san}.`
        : `${action.label} is now your repertoire move here.`
    },
    onSuccess: (text) => {
      setMarkError(null)
      setAnnouncement(text)
      return queryClient.invalidateQueries({ queryKey: ['repertoire', playerId] })
    },
    onError: (e) => {
      setAnnouncement('')
      setMarkError(`Could not change your repertoire: ${e.message}`)
    },
  })
  const marks: TreeMarks | null = repColor && repertoire.isSuccess
    ? { color: repColor, byKey: repByKey, busy: mark.isPending, onMark: (a) => mark.mutate(a) }
    : null

  const nodes = useMemo(() => query.data?.nodes ?? [], [query.data])
  // Fen keys from the root down to the selected node (first match), so its
  // branch opens and only that occurrence shows the board.
  const selectedPath = useMemo(
    () => (selectedKey ? findPath(nodes, selectedKey) ?? [] : []),
    [nodes, selectedKey],
  )

  // The view's controls need no data: they are there while it loads too.
  const controls = (
    <div className="filter-row sm:ml-auto">
      <FilterGroup label="You play">
        <ColorToggle value={colorFilter} onChange={setColorFilter} />
      </FilterGroup>
      <FilterGroup label="Min games per branch">
        <SegmentedControl
          label="Min games per branch"
          value={minVisits}
          onChange={setMinVisits}
          options={MIN_VISITS_OPTIONS.map((n) => ({ value: n, label: n }))}
        />
      </FilterGroup>
    </div>
  )

  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />

  // While the tree loads the view renders the same elements around it (the
  // controls keep a focus, the help text stays put); only the counts and the
  // tree itself have placeholders.
  const loading = query.isLoading
  // Total games visible at root = sum of visits across top-level branches.
  // This is how many of your games made it into the tree at the current
  // threshold — handy to compare against your total analyzed-games count.
  const reachable = nodes.reduce((s, n) => s + n.visit_count, 0)

  return (
    <>
      <div className="filter-row mb-3 text-sm">
        {loading ? <SkeletonText className="w-56" /> : (
        <span className="min-w-0" style={{ color: 'var(--text-secondary)' }}>
          {nodes.length} first {nodes.length === 1 ? 'move' : 'moves'} · {reachable} games shown
          {colorFilter !== 'all' && (
            <span style={{ color: 'var(--text-muted)' }}>
              {' '}(you as {colorFilter})
            </span>
          )}
        </span>
        )}
        {controls}
      </div>

      {/* The help text needs no data: while loading it is there already when
          one colour is in view (the repertoire's marks come with it). */}
      {(loading ? colorFilter !== 'all' : marks && nodes.length > 0) && (
        <p className="text-xs mb-2 max-w-4xl" style={{ color: 'var(--text-muted)' }}>
          Build your repertoire here: the star button beside each of your moves marks it as the move
          you intend to play in that position. One move per position: marking another replaces it,
          pressing it again unmarks it. A marked move says &ldquo;your move&rdquo;; a move you
          played instead says &ldquo;leaves repertoire&rdquo;. The Repertoire view shows where your
          games leave it.
        </p>
      )}
      <div role="status" aria-live="polite" className="sr-only">{announcement}</div>
      {markError && (
        <p role="alert" className="text-sm mb-2" style={{ color: 'var(--text-danger)' }}>{markError}</p>
      )}

      {loading ? (
        // The first moves with their children right under them (the top
        // level opens by default), as the real tree: no gap within a branch,
        // 4 px between branches; a star button's width beside the rows when
        // one colour is in view.
        <LoadingRegion label="Loading…" className="space-y-1">
          {TREE_PLACEHOLDER_BRANCHES.map((children, i) => (
            <div key={i}>
              {[0, ...Array.from({ length: children }, () => 1)].map((depth, j) => (
                <div key={j} className={depth > 0 ? 'pl-3 sm:pl-5' : ''}>
                  <div className="flex gap-1">
                    <div className="@container min-w-0 flex-1">
                      <SkeletonCard className={`${TREE_ROW_CLASS} rounded`}>
                        <span className="[grid-area:caret]" />
                        <SkeletonText className="[grid-area:san] w-14" />
                        <SkeletonText className="[grid-area:games] text-sm w-16" />
                        {/* A CPL only on the player's own moves (White's at
                            even depth, Black's at odd), as in the tree: on a
                            narrow row the opponent's rows have only the bar
                            on their second line, so they are lower. */}
                        {(colorFilter === 'white' ? depth % 2 === 0 : colorFilter === 'black' && depth % 2 === 1)
                          ? <SkeletonText className="[grid-area:cpl] text-sm w-12" />
                          : <span className="[grid-area:cpl]" />}
                        <span className="[grid-area:wdl] min-w-0"><Skeleton className="h-2" /></span>
                        <SkeletonText className="[grid-area:score] text-sm w-9 justify-self-end" />
                      </SkeletonCard>
                    </div>
                    {colorFilter !== 'all' && <span className="w-9 shrink-0" />}
                  </div>
                </div>
              ))}
            </div>
          ))}
        </LoadingRegion>
      ) : nodes.length === 0 ? (
        <AnalysisEmpty playerId={playerId}>
          No opening data in this range and tempo at min ≥ {minVisits} games. Try
          lowering the threshold or picking a wider range.
        </AnalysisEmpty>
      ) : (
        <div className="space-y-1">
          {nodes.map((node) => (
            <TreeNode
              key={node.fen_key}
              node={node}
              depth={0}
              parentKey={START_FEN_KEY}
              marks={marks}
              defaultExpanded
              showCpl={colorFilter !== 'all'}
              path={selectedPath[0] === node.fen_key ? selectedPath : null}
              onSelect={selectNode}
              gamesHref={(key) => withScope(
                `/players/${playerId}/games?${new URLSearchParams({
                  position: key,
                  ...(colorFilter !== 'all' ? { color: colorFilter } : {}),
                  analyzed: 'yes',
                })}`,
                range,
                timeClass,
              )}
              orientation={colorFilter === 'black' ? 'black' : 'white'}
            />
          ))}
        </div>
      )}
    </>
  )
}

function ColorToggle({ value, onChange }: { value: ColorFilter; onChange: (v: ColorFilter) => void }) {
  return (
    <SegmentedControl
      label="You play"
      value={value}
      onChange={onChange}
      options={[
        { value: 'all', label: 'All' },
        { value: 'white', label: '♔ White' },
        { value: 'black', label: '♚ Black' },
      ]}
    />
  )
}

/**
 * One node's row: a grid that adapts to the row's own width (the node's box
 * is a container; deeper nodes are narrower).
 * - narrow (under 22.5rem): move, games and score on line one; CPL and the
 *   W/D/L bar on line two;
 * - from 22.5rem: one line, compact columns;
 * - from 48rem: one line over the whole row: the move takes the free width,
 *   games, CPL, an 11rem bar and the score keep fixed columns at the right
 *   edge (so they line up at every depth).
 */
const TREE_ROW_CLASS = [
  'w-full grid items-center gap-x-1.5 gap-y-1 rounded px-3 py-2 border text-left hover:opacity-90',
  "grid-cols-[1rem_1fr_auto_auto] [grid-template-areas:'caret_san_games_score'_'._cpl_wdl_wdl']",
  '@min-[22.5rem]:grid-cols-[1rem_1fr_4.75rem_3.5rem_minmax(4rem,8rem)_2.75rem]',
  "@min-[22.5rem]:[grid-template-areas:'caret_san_games_cpl_wdl_score']",
  '@3xl:gap-x-3 @3xl:grid-cols-[1rem_1fr_5rem_6rem_11rem_3rem]',
].join(' ')

// The tree while it loads: two first moves, each opened (the top level opens
// by default) with this many replies under it.
const TREE_PLACEHOLDER_BRANCHES = [6, 3]

function cplColorClass(avg: number, hasCpl: boolean): string {
  if (!hasCpl) return ''
  if (avg >= 100) return 'text-red-400'
  if (avg >= 50) return 'text-orange-400'
  if (avg >= 20) return 'text-yellow-400'
  return 'text-green-400'
}

/** Fen keys from a top-level node down to the first node with `key`. */
function findPath(nodes: OpeningTreeNode[], key: string): string[] | null {
  for (const n of nodes) {
    if (n.fen_key === key) return [n.fen_key]
    const below = findPath(n.children, key)
    if (below) return [n.fen_key, ...below]
  }
  return null
}

type MarkAction =
  | { kind: 'set'; parentKey: string; san: string; label: string }
  | { kind: 'unset'; entry: RepertoireEntry; label: string }

/** The repertoire of the colour in view, for marking the tree's moves. */
interface TreeMarks {
  color: RepertoireColor
  /** Entries by the position before the move. */
  byKey: Map<string, RepertoireEntry>
  busy: boolean
  onMark: (action: MarkAction) => void
}

/** "1. e4" or "1... e5" for the move at this depth (depth 0 = ply 1). */
function moveLabel(depth: number, san: string): string {
  const number = Math.floor(depth / 2) + 1
  return `${number}${depth % 2 === 0 ? '.' : '...'} ${san}`
}

function TreeNode({
  node,
  depth,
  parentKey,
  marks,
  defaultExpanded = false,
  showCpl,
  path,
  onSelect,
  gamesHref,
  orientation,
}: {
  node: OpeningTreeNode
  depth: number
  /** The position before this node's move (the initial position at depth 0). */
  parentKey: string
  /** Null when no single colour is in view (or the repertoire is loading). */
  marks: TreeMarks | null
  defaultExpanded?: boolean
  showCpl: boolean
  /** The selected path when this node is on it (path[depth] is this node). */
  path: string[] | null
  onSelect: (key: string | null) => void
  gamesHref: (fenKey: string) => string
  orientation: 'white' | 'black'
}) {
  const onPath = path !== null
  const selected = onPath && path.length === depth + 1
  const [open, setOpen] = useState(defaultExpanded || (onPath && !selected))
  const hasChildren = node.children.length > 0
  // CPL is only meaningful when (a) this node represents a user-played move
  // (user_move_count > 0) AND (b) we're filtered to one colour so the user's
  // role at each depth is unambiguous.
  const hasCpl = showCpl && node.user_move_count > 0
  // With one colour in view, the moves at even depths are White's: the
  // player's own moves are those of the colour in view.
  const userMove = marks !== null && (depth % 2 === 0) === (marks.color === 'white')
  const entry = marks && userMove ? marks.byKey.get(parentKey) : undefined
  const isMine = entry !== undefined && entry.after_fen_key === node.fen_key
  const leaves = entry !== undefined && !isMine
  const label = moveLabel(depth, node.san)

  // Each level is indented one step from its parent (the children render
  // inside this box): 12 px below 640, 20 px from there. The row's grid
  // follows the width of the row itself (its own container), without the
  // repertoire button beside it.
  return (
    <div className={depth > 0 ? 'pl-3 sm:pl-5' : ''}>
      <div className="flex items-stretch gap-1">
      <div className="@container min-w-0 flex-1">
      <button
        onClick={() => {
          // Select the node (board + link to its games) and open or close
          // its branch; clicking the selected node again deselects it.
          if (hasChildren) setOpen((o) => (selected ? !o : true))
          onSelect(selected ? null : node.fen_key)
        }}
        className={`${TREE_ROW_CLASS} h-full ${selected ? 'border-indigo-500' : ''}`}
        style={{
          background: 'var(--bg-card)',
          borderColor: selected ? '#6366f1' : 'var(--border)',
          cursor: 'pointer',
        }}
        aria-expanded={hasChildren ? open : undefined}
      >
        <span className="[grid-area:caret] text-center" style={{ color: 'var(--text-muted)' }} aria-hidden>
          {hasChildren ? (open ? '▾' : '▸') : '·'}
        </span>
        <span className="[grid-area:san]" style={{ color: 'var(--text-primary)' }}>
          <span className="font-mono whitespace-nowrap">{node.san}</span>
          {isMine && (
            <span
              className="ml-1.5 inline-block rounded border px-1 text-[11px] leading-4"
              style={{ borderColor: 'var(--accent-bg)', color: 'var(--text-primary)' }}
            >
              <span aria-hidden>★ </span>your move
            </span>
          )}
          {leaves && (
            <span
              className="ml-1.5 inline-block text-[11px] leading-4"
              style={{ color: 'var(--warning)' }}
            >
              <span aria-hidden>↳ </span>leaves repertoire
            </span>
          )}
        </span>
        <span className="[grid-area:games] text-sm whitespace-nowrap" style={{ color: 'var(--text-secondary)' }}>
          {node.visit_count} games
        </span>
        <span className={`[grid-area:cpl] text-sm font-medium whitespace-nowrap ${cplColorClass(node.avg_cp_loss, hasCpl)}`}>
          {hasCpl && `${node.avg_cp_loss.toFixed(0)} CPL`}
        </span>
        <span className="[grid-area:wdl] min-w-0">
          <WdlBar wins={node.wins} draws={node.draws} losses={node.losses} width="fill" />
        </span>
        <span className={`[grid-area:score] text-sm font-bold text-right whitespace-nowrap ${scoreColor(node.score_rate)}`}>
          {Math.round(node.score_rate * 100)}%
        </span>
      </button>
      </div>
      {marks && userMove ? (
        <button
          type="button"
          aria-pressed={isMine}
          aria-label={`${label}: your repertoire move`}
          title={isMine
            ? `${label} is your repertoire move here. Click to unmark it.`
            : entry
              ? `Make ${label} your repertoire move here, instead of ${entry.san}`
              : `Mark ${label} as your repertoire move in this position`}
          // Not `disabled` while a change is saved: that would drop the
          // keyboard focus. A press then does nothing.
          aria-disabled={marks.busy || undefined}
          onClick={() => {
            if (marks.busy) return
            marks.onMark(isMine && entry
              ? { kind: 'unset', entry, label }
              : { kind: 'set', parentKey, san: node.san, label })
          }}
          className="w-9 shrink-0 rounded border text-base transition-colors hover:border-indigo-500 aria-disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--focus-ring)]"
          style={{
            background: isMine ? 'var(--accent-bg)' : 'var(--bg-card)',
            borderColor: isMine ? 'var(--accent-bg)' : 'var(--border)',
            color: isMine ? 'var(--on-accent)' : 'var(--text-secondary)',
          }}
        >
          <span aria-hidden>{isMine ? '★' : '☆'}</span>
        </button>
      ) : marks !== null && (
        // Keeps the columns of the opponent's rows in line with the player's.
        <span className="w-9 shrink-0" aria-hidden />
      )}
      </div>
      {selected && (
        <div
          className="flex flex-wrap items-start gap-4 rounded border px-3 py-3 mt-1 ml-3 sm:ml-5"
          style={{ background: 'var(--bg-card)', borderColor: 'var(--border)' }}
        >
          <div className="w-50 max-w-full aspect-square shrink-0">
            <Chessboard options={{
              position: `${node.fen_key} 0 1`,
              boardOrientation: orientation,
              allowDragging: false,
            }} />
          </div>
          <div className="text-sm space-y-2 min-w-0 flex-1 basis-64 max-w-2xl" style={{ color: 'var(--text-secondary)' }}>
            <p>
              After <span className="font-mono">{node.san}</span>: {node.visit_count} games on
              this line, scored {Math.round(node.score_rate * 100)}%.
            </p>
            <Link
              to={gamesHref(node.fen_key)}
              className="inline-block text-indigo-400 hover:text-indigo-300"
            >
              Show the games that reach this position →
            </Link>
            <p className="text-xs" style={{ color: 'var(--text-muted)' }}>
              Counts every game that reaches this position at any point, so
              games that got here by another move order are included too.
            </p>
          </div>
        </div>
      )}
      {open && node.children.map((child) => (
        <TreeNode
          key={child.fen_key}
          node={child}
          depth={depth + 1}
          parentKey={node.fen_key}
          marks={marks}
          showCpl={showCpl}
          path={onPath && path[depth + 1] === child.fen_key ? path : null}
          onSelect={onSelect}
          gamesHref={gamesHref}
          orientation={orientation}
        />
      ))}
    </div>
  )
}
