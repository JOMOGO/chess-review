import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Chessboard } from 'react-chessboard'
import { getOpeningTree, type TimeClassFilter, type TimeRange } from '../api/client'
import type { OpeningTreeNode } from '../api/client'
import { scoreColor } from '../lib/openings'
import WdlBar from '../components/WdlBar'
import QueryError from '../components/QueryError'
import AnalysisEmpty from '../components/AnalysisEmpty'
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

  const nodes = useMemo(() => query.data?.nodes ?? [], [query.data])
  // Fen keys from the root down to the selected node (first match), so its
  // branch opens and only that occurrence shows the board.
  const selectedPath = useMemo(
    () => (selectedKey ? findPath(nodes, selectedKey) ?? [] : []),
    [nodes, selectedKey],
  )

  if (query.isLoading) return <p style={{ color: 'var(--text-secondary)' }}>Loading…</p>
  if (query.isError) return <QueryError error={query.error} onRetry={() => query.refetch()} />

  // Total games visible at root = sum of visits across top-level branches.
  // This is how many of your games made it into the tree at the current
  // threshold — handy to compare against your total analyzed-games count.
  const reachable = nodes.reduce((s, n) => s + n.visit_count, 0)

  return (
    <>
      <div className="flex items-center gap-3 mb-3 flex-wrap text-sm">
        <span style={{ color: 'var(--text-secondary)' }}>
          {nodes.length} first {nodes.length === 1 ? 'move' : 'moves'} · {reachable} games shown
          {colorFilter !== 'all' && (
            <span style={{ color: 'var(--text-muted)' }}>
              {' '}(you as {colorFilter})
            </span>
          )}
        </span>
        <span className="ml-auto inline-flex items-center gap-2 flex-wrap">
          <span className="text-xs uppercase tracking-wide" style={{ color: 'var(--text-muted)' }}>
            You play
          </span>
          <ColorToggle value={colorFilter} onChange={setColorFilter} />

          <span className="text-xs uppercase tracking-wide ml-3" style={{ color: 'var(--text-muted)' }}>
            Min games per branch
          </span>
          <div className="inline-flex rounded border overflow-hidden text-xs" style={{ borderColor: 'var(--border)' }}>
            {MIN_VISITS_OPTIONS.map((n) => (
              <button
                key={n}
                onClick={() => setMinVisits(n)}
                className={`px-2.5 py-1 transition-colors ${minVisits === n ? 'font-semibold' : ''}`}
                style={{
                  background: minVisits === n ? 'var(--accent-bg, #4f46e5)' : 'transparent',
                  color: minVisits === n ? 'white' : 'var(--text-secondary)',
                }}
              >
                {n}
              </button>
            ))}
          </div>
        </span>
      </div>

      {nodes.length === 0 ? (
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
  const opts: { v: ColorFilter; label: string }[] = [
    { v: 'all', label: 'All' },
    { v: 'white', label: '♔ White' },
    { v: 'black', label: '♚ Black' },
  ]
  return (
    <div className="inline-flex rounded border overflow-hidden text-xs" style={{ borderColor: 'var(--border)' }}>
      {opts.map((o) => (
        <button
          key={o.v}
          onClick={() => onChange(o.v)}
          className={`px-2.5 py-1 transition-colors ${value === o.v ? 'font-semibold' : ''}`}
          style={{
            background: value === o.v ? 'var(--accent-bg, #4f46e5)' : 'transparent',
            color: value === o.v ? 'white' : 'var(--text-secondary)',
          }}
        >
          {o.label}
        </button>
      ))}
    </div>
  )
}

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

function TreeNode({
  node,
  depth,
  defaultExpanded = false,
  showCpl,
  path,
  onSelect,
  gamesHref,
  orientation,
}: {
  node: OpeningTreeNode
  depth: number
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

  return (
    <div style={{ paddingLeft: depth * 20 }}>
      <button
        onClick={() => {
          // Select the node (board + link to its games) and open or close
          // its branch; clicking the selected node again deselects it.
          if (hasChildren) setOpen((o) => (selected ? !o : true))
          onSelect(selected ? null : node.fen_key)
        }}
        className={`w-full flex items-center gap-3 rounded px-3 py-2 border text-left hover:opacity-90 ${
          selected ? 'border-indigo-500' : ''
        }`}
        style={{
          background: 'var(--bg-card)',
          borderColor: selected ? '#6366f1' : 'var(--border)',
          cursor: 'pointer',
        }}
        aria-expanded={hasChildren ? open : undefined}
      >
        <span className="w-4 text-center" style={{ color: 'var(--text-muted)' }} aria-hidden>
          {hasChildren ? (open ? '▾' : '▸') : '·'}
        </span>
        <span className="font-mono w-16" style={{ color: 'var(--text-primary)' }}>
          {node.san}
        </span>
        <span className="text-sm w-20" style={{ color: 'var(--text-secondary)' }}>
          {node.visit_count} games
        </span>
        {hasCpl ? (
          <span className={`text-sm font-medium w-24 ${cplColorClass(node.avg_cp_loss, hasCpl)}`}>
            {node.avg_cp_loss.toFixed(0)} CPL
          </span>
        ) : (
          <span className="w-24" />
        )}
        <WdlBar wins={node.wins} draws={node.draws} losses={node.losses} width={80} />
        <span className={`text-sm font-bold w-12 text-right ${scoreColor(node.score_rate)}`}>
          {Math.round(node.score_rate * 100)}%
        </span>
      </button>
      {selected && (
        <div
          className="flex flex-wrap items-start gap-4 rounded border px-3 py-3 mt-1"
          style={{ background: 'var(--bg-card)', borderColor: 'var(--border)', marginLeft: 20 }}
        >
          <div style={{ width: 200, height: 200 }}>
            <Chessboard options={{
              position: `${node.fen_key} 0 1`,
              boardOrientation: orientation,
              allowDragging: false,
            }} />
          </div>
          <div className="text-sm space-y-2" style={{ color: 'var(--text-secondary)' }}>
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
